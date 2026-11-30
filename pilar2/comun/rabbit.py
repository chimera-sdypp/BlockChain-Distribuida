"""Conexión a RabbitMQ: reconexión, colas durables, publicar y consumir con ack manual.

Una instancia por uso. La que consume (`consumir` bloquea su hilo) publica sólo desde el
manejador. Para publicar desde otros hilos (por ejemplo un endpoint HTTP) se usa otra
instancia: es segura entre hilos y, después de `conectar`, se mantiene viva sola.
"""

import json
import logging
import socket
import ssl
import threading
import time
from functools import partial

import pika
import redis
from pika.exceptions import AMQPChannelError, AMQPConnectionError

log = logging.getLogger(__name__)

# socket.gaierror: pika no envuelve la falla de DNS (por ejemplo, el pod arranca antes que el DNS del
# cluster resuelva «rabbitmq»); sin esto, el hilo que conecta muere y el servicio nunca queda listo.
# ssl.SSLError: tampoco envuelve una falla de TLS (por ejemplo, un certificado que no verifica, BC-125).
ERRORES = (AMQPConnectionError, AMQPChannelError, socket.gaierror, ssl.SSLError)
# Fallas de la infraestructura, no del mensaje: por ejemplo, Redis mientras Sentinel elige otro primario.
# ReadOnlyError: se escribió en el primario viejo, que ya pasó a ser réplica.
TRANSITORIOS = ERRORES + (redis.ConnectionError, redis.TimeoutError, redis.ReadOnlyError)
# BC-126: una falla de la infraestructura no devuelve el mensaje (nack con requeue), porque RabbitMQ 4 descarta el
# de una cola quorum entregado más de 20 veces (delivery-limit), sin DLQ: con dos NCT, ~20 s sin Redis alcanzaban.
# Se publica una copia con el número de reintento en REINTENTO (una copia empieza de cero en el delivery-limit) y
# se hace ack del original. La espera crece 1, 2, 4, 8, 8… s; tras REINTENTOS_MAXIMOS (unos 5 min) se descarta, y
# las transacciones las recupera el reconciliador del NCT. El delivery-limit sigue frenando a un mensaje que
# tira abajo al consumidor una y otra vez.
ESPERA_TRANSITORIO = 1  # segundos antes del primer reintento, para no girar en vacío
ESPERA_MAXIMA = 8
REINTENTOS_MAXIMOS = 40
REINTENTO = "x-reintento"
LATIDO = 30  # heartbeat de AMQP, en segundos


def opciones_tls(config):
    """Con TLS_CA, AMQP por TLS (BC-125): verifica el certificado de RabbitMQ y su nombre. Sin ella, None."""
    if not getattr(config, "tls_ca", None):
        return None
    return pika.SSLOptions(ssl.create_default_context(cafile=config.tls_ca), server_hostname=config.rabbit_host)


class Rabbit:
    def __init__(self, config, colas=()):
        self._parametros = pika.ConnectionParameters(
            host=config.rabbit_host, port=config.rabbit_puerto, virtual_host=config.rabbit_vhost,
            credentials=pika.PlainCredentials(config.rabbit_usuario, config.rabbit_clave),
            heartbeat=LATIDO, blocked_connection_timeout=60, ssl_options=opciones_tls(config))
        self._colas = tuple(colas)
        self._prefetch = config.rabbit_prefetch
        self._conexion = self._canal = None
        self._lock = threading.RLock()  # reentrante: el manejador de `tomar` puede publicar
        self._consumiendo = False
        self._detenido = False
        self._latiendo = False
        self._suscripto = False
        self._exchanges = set()  # los ya declarados en la conexión actual

    def conectado(self):
        return self._conexion is not None and self._conexion.is_open

    def conectar(self):
        """Conecta (reintenta con espera creciente, hasta 30 s) y declara las colas."""
        espera = 1
        while not self._detenido:
            with self._lock:
                if self.conectado():
                    break
                try:
                    self._abrir()
                    break
                except ERRORES as error:
                    self._cerrar()
                    motivo = repr(error)
            log.warning("RabbitMQ no responde (%s); reintento en %d s", motivo, espera)
            time.sleep(espera)
            espera = min(espera * 2, 30)
        if not self._latiendo:
            self._latiendo = True
            threading.Thread(target=self._latir, name="rabbit-latido", daemon=True).start()

    def publicar(self, cola, mensaje):
        """Publica el dict como JSON persistente y espera la confirmación del broker.

        Si la conexión se había caído la reabre y reintenta una vez (salvo en la
        instancia que consume, que se reconecta en su propio bucle).
        """
        self._publicar("", cola, mensaje, mandatory=True)

    def avisar(self, exchange, clave, mensaje):
        """Publica un aviso en un exchange topic (por ejemplo `eventos`, `bloque.confirmado`).

        Lo reciben todos los suscriptores atados a esa clave; si no hay ninguno, el aviso se
        pierde sin error (a diferencia de `publicar`, que exige que la cola exista).
        """
        self._publicar(exchange, clave, mensaje, mandatory=False)

    def suscribir(self, exchange, claves, manejador):
        """Bloquea el hilo: recibe los avisos de `exchange` con esas claves y llama a manejador(clave, dict).

        Usa una cola exclusiva propia, que RabbitMQ borra al cerrarse la conexión: cada
        suscriptor (por ejemplo, cada pod) recibe todos los avisos. Si se corta la conexión,
        reconecta y vuelve a declarar el exchange, la cola y las ataduras. Los avisos que
        lleguen mientras está desconectado se pierden. Se corta con `detener`.
        """
        self._consumiendo = True
        try:
            while not self._detenido:
                self.conectar()
                try:
                    self._declarar_exchange(exchange)
                    cola = self._canal.queue_declare("", exclusive=True, auto_delete=True).method.queue
                    for clave in claves:
                        self._canal.queue_bind(cola, exchange, routing_key=clave)
                    self._canal.basic_consume(cola, partial(self._entregar_aviso, exchange, manejador))
                    self._suscripto = True
                    self._canal.start_consuming()
                except ERRORES as error:
                    log.warning("Se cortó la suscripción a %s (%r); reconecto", exchange, error)
                    self._cerrar()
                finally:
                    self._suscripto = False
        finally:
            self._consumiendo = False
            self._cerrar()

    def tomar(self, cola, manejador):
        """Saca UN mensaje de la cola y llama a manejador(dict), con ack manual (para repartir por HTTP).

        Si el manejador termina bien, ack y devuelve lo que devolvió; si lanza, el mensaje vuelve
        a la cola (nack con requeue) y la excepción sigue. Con la cola vacía devuelve None.
        Como `publicar`, reabre la conexión si se había caído y reintenta una vez.
        """
        with self._lock:
            for intento in (1, 2):
                try:
                    if not self.conectado():
                        self._abrir()
                    metodo, _, cuerpo = self._canal.basic_get(cola, auto_ack=False)
                    break
                except ERRORES:
                    self._cerrar()
                    if intento == 2:
                        raise
            if metodo is None:
                return None
            try:
                resultado = manejador(json.loads(cuerpo))
            except Exception:
                self._canal.basic_nack(metodo.delivery_tag, requeue=True)
                raise
            self._canal.basic_ack(metodo.delivery_tag)
            return resultado

    def en_cola(self, cola):
        """Cuántos mensajes esperan en la cola sin entregarse a nadie (no cuenta los que tiene un consumidor)."""
        with self._lock:
            for intento in (1, 2):
                try:
                    if not self.conectado():
                        self._abrir()
                    return self._canal.queue_declare(cola, passive=True).method.message_count
                except ERRORES:
                    self._cerrar()
                    if intento == 2:
                        raise

    def suscripto(self):
        """True cuando la cola de `suscribir` ya está atada y recibiendo."""
        return self._suscripto

    def _publicar(self, exchange, clave, mensaje, mandatory):
        cuerpo = json.dumps(mensaje).encode()
        propiedades = pika.BasicProperties(content_type="application/json", delivery_mode=2)
        with self._lock:
            intentos = 1 if self._consumiendo else 2
            for intento in range(1, intentos + 1):
                try:
                    if not self.conectado():
                        if self._consumiendo:
                            raise AMQPConnectionError("se cayó la conexión del consumidor")
                        self._abrir()
                    if exchange:
                        self._declarar_exchange(exchange)
                    self._canal.basic_publish(exchange, clave, cuerpo, propiedades, mandatory=mandatory)
                    return
                except ERRORES:
                    if not self._consumiendo:
                        self._cerrar()
                    if intento == intentos:
                        raise

    def _declarar_exchange(self, exchange):
        """Idempotente: si ya existe con la misma forma (como `eventos` en colas.json), no cambia nada."""
        if exchange not in self._exchanges:
            self._canal.exchange_declare(exchange, exchange_type="topic", durable=True)
            self._exchanges.add(exchange)

    def consumir(self, cola, manejador):
        """Bloquea el hilo: por cada mensaje llama a manejador(dict) y hace ack si termina bien.

        Si el manejador falla por el mensaje, vuelve a la cola una vez; si vuelve a fallar, se
        descarta (queda el error en el log). Si falla por RabbitMQ o Redis caídos, se reintenta con
        espera creciente durante unos 5 minutos (BC-126). Si se corta la conexión, reconecta y sigue.
        """
        self._consumiendo = True
        try:
            while not self._detenido:
                self.conectar()
                try:
                    self._canal.basic_consume(cola, partial(self._entregar, cola, manejador, copiar=True))
                    self._canal.start_consuming()
                except ERRORES as error:
                    log.warning("Se cortó el consumo de %s (%r); reconecto", cola, error)
                    self._cerrar()
        finally:
            self._consumiendo = False
            self._cerrar()

    def detener(self):
        """Corta `consumir` o `suscribir` (se puede llamar desde otro hilo) y el latido."""
        self._detenido = True
        conexion, canal = self._conexion, self._canal
        if self._consumiendo and conexion is not None and conexion.is_open:
            conexion.add_callback_threadsafe(canal.stop_consuming)

    def _entregar_aviso(self, exchange, manejador, canal, metodo, propiedades, cuerpo):
        """Como _entregar, pero el manejador recibe también la clave del aviso (`bloque.confirmado`, …)."""
        self._entregar(exchange, partial(manejador, metodo.routing_key), canal, metodo, propiedades, cuerpo)

    def _entregar(self, cola, manejador, canal, metodo, propiedades, cuerpo, copiar=False):
        """Con copiar (las colas de `consumir`), una falla de la infraestructura vuelve como copia (BC-126). Los
        avisos de `suscribir` van en una cola clásica exclusiva, sin delivery-limit: ahí se devuelve el mensaje."""
        try:
            manejador(json.loads(cuerpo))
        except TRANSITORIOS as error:
            if not copiar:
                log.warning("Falló un mensaje de %s por la infraestructura (%r); vuelve a la cola", cola, error)
                time.sleep(ESPERA_TRANSITORIO)
                canal.basic_nack(metodo.delivery_tag, requeue=True)
                return
            reintento = int((propiedades.headers or {}).get(REINTENTO, 0)) + 1
            if reintento > REINTENTOS_MAXIMOS:
                log.error("Falló un mensaje de %s por la infraestructura %d veces (%r); se descarta",
                          cola, reintento, error)
                canal.basic_nack(metodo.delivery_tag, requeue=False)
                return
            espera = min(ESPERA_TRANSITORIO * 2 ** (reintento - 1), ESPERA_MAXIMA)
            log.warning("Falló un mensaje de %s por la infraestructura (%r); reintento %d en %g s",
                        cola, error, reintento, espera)
            time.sleep(espera)
            copia = pika.BasicProperties(content_type=propiedades.content_type, delivery_mode=2,
                                         headers={**(propiedades.headers or {}), REINTENTO: reintento})
            # Primero la copia (con confirmación) y después el ack: si el pod muere en el medio, queda repetido, no
            # perdido. Si la copia no se puede publicar, la excepción corta el consumo y el original vuelve solo.
            canal.basic_publish("", cola, cuerpo, copia, mandatory=True)
            canal.basic_ack(metodo.delivery_tag)
        except Exception:
            reencolar = not metodo.redelivered
            log.exception("Falló un mensaje de %s; %s", cola,
                          "vuelve a la cola" if reencolar else "se descarta")
            canal.basic_nack(metodo.delivery_tag, requeue=reencolar)
        else:
            canal.basic_ack(metodo.delivery_tag)

    def _abrir(self):
        self._conexion = pika.BlockingConnection(self._parametros)
        self._canal = self._conexion.channel()
        self._canal.confirm_delivery()
        self._canal.basic_qos(prefetch_count=self._prefetch)
        self._exchanges = set()
        for cola in self._colas:
            # quorum: la cola se replica en los nodos del cluster de RabbitMQ.
            self._canal.queue_declare(cola, durable=True, arguments={"x-queue-type": "quorum"})
        log.info("Conectado a RabbitMQ en %s:%s", self._parametros.host, self._parametros.port)

    def _cerrar(self):
        try:
            if self.conectado():
                self._conexion.close()
        except Exception:
            pass
        self._conexion = self._canal = None

    def _latir(self):
        """Sin un consumidor, nadie atiende los heartbeats: este hilo lo hace y reconecta."""
        while not self._detenido:
            time.sleep(LATIDO / 3)
            with self._lock:
                if self._consumiendo or self._detenido:
                    continue
                try:
                    if self.conectado():
                        self._conexion.process_data_events(0)
                    else:
                        self._abrir()
                except ERRORES as error:
                    log.warning("RabbitMQ no responde (%r); reintento", error)
                    self._cerrar()
