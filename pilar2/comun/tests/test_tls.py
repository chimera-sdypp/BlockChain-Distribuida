"""BC-124/125: los clientes de comun/ contra Redis y RabbitMQ que atienden sólo por TLS, como en el cluster.

Levanta cada uno en Docker con un certificado de una CA de prueba. Corre con INTEGRACION=1 y Docker.
"""

import datetime
import ipaddress
import os
import shutil
import socket
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest
import redis
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from comun import Rabbit, redisdb
from comun.rabbit import ERRORES

pytestmark = pytest.mark.skipif(os.environ.get("INTEGRACION") != "1" or not shutil.which("docker"),
                                reason="necesita Docker (INTEGRACION=1)")

REDIS_IMAGEN = "redis:8.0.6-alpine"
RABBIT_IMAGEN = "rabbitmq:4.1.8-alpine"
CLAVE = "clave-de-prueba"


def _nombre(texto):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, texto)])


def _pem(carpeta, nombre, certificado, clave=None):
    (carpeta / f"{nombre}.crt").write_bytes(certificado.public_bytes(serialization.Encoding.PEM))
    if clave:
        (carpeta / f"{nombre}.key").write_bytes(clave.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))


def _ca_y_servidor(carpeta, nombre_ca="ca de prueba"):
    """Una CA y un certificado de servidor para localhost firmado por ella, en carpeta/{ca,tls}.{crt,key}."""
    carpeta.mkdir()
    ahora = datetime.datetime.now(datetime.timezone.utc)
    clave_ca = ec.generate_private_key(ec.SECP256R1())
    ca = (x509.CertificateBuilder().subject_name(_nombre(nombre_ca)).issuer_name(_nombre(nombre_ca))
          .public_key(clave_ca.public_key()).serial_number(x509.random_serial_number())
          .not_valid_before(ahora).not_valid_after(ahora + datetime.timedelta(days=1))
          .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
          .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True,
                                       content_commitment=False, key_encipherment=False, data_encipherment=False,
                                       key_agreement=False, encipher_only=False, decipher_only=False), critical=True)
          .add_extension(x509.SubjectKeyIdentifier.from_public_key(clave_ca.public_key()), critical=False)
          .sign(clave_ca, hashes.SHA256()))
    clave = ec.generate_private_key(ec.SECP256R1())
    servidor = (x509.CertificateBuilder().subject_name(_nombre("localhost")).issuer_name(ca.subject)
                .public_key(clave.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(ahora).not_valid_after(ahora + datetime.timedelta(days=1))
                .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost"),
                                                            x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
                               critical=False)
                .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                # Python 3.13+ verifica en modo estricto: hace falta el identificador de la CA (cert-manager lo pone).
                .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(clave_ca.public_key()), critical=False)
                .sign(clave_ca, hashes.SHA256()))
    _pem(carpeta, "ca", ca)
    _pem(carpeta, "tls", servidor, clave)
    for archivo in carpeta.iterdir():
        archivo.chmod(0o644)  # el usuario del contenedor (redis, rabbitmq) tiene que leer la clave
    carpeta.chmod(0o755)
    return carpeta / "ca.crt"


def _puerto_libre():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def contenedor():
    """Arranca contenedores y los borra al final."""
    ids = []

    def arrancar(*argumentos):
        ids.append(subprocess.run(["docker", "run", "-d", "--rm", *argumentos], check=True,
                                  capture_output=True, text=True).stdout.strip())
        return ids[-1]

    yield arrancar
    for id_ in ids:
        subprocess.run(["docker", "rm", "-f", id_], capture_output=True)


def _esperar(funcion, segundos=90):
    fin = time.monotonic() + segundos
    while True:
        try:
            return funcion()
        except Exception:
            if time.monotonic() > fin:
                raise
            time.sleep(1)


def test_redis_solo_por_tls(tmp_path, contenedor):
    ca = _ca_y_servidor(tmp_path / "certs")
    puerto = _puerto_libre()
    contenedor("-p", f"127.0.0.1:{puerto}:6379", "-v", f"{ca.parent}:/tls:ro", REDIS_IMAGEN,
               "redis-server", "--port", "0", "--tls-port", "6379", "--tls-cert-file", "/tls/tls.crt",
               "--tls-key-file", "/tls/tls.key", "--tls-ca-cert-file", "/tls/ca.crt", "--tls-auth-clients", "no",
               "--requirepass", CLAVE)
    config = SimpleNamespace(redis_host="localhost", redis_puerto=puerto, redis_clave=CLAVE, redis_sentinels=[],
                             redis_master="mymaster", tls_ca=str(ca))
    cliente = redisdb.conectar(config)
    assert _esperar(cliente.ping)
    cliente.set("bc124", "ok")
    assert cliente.get("bc124") == "ok"

    # Sin TLS no hay puerto que atienda; con otra CA, el certificado no se acepta.
    sin_tls = redisdb.conectar(SimpleNamespace(**{**vars(config), "tls_ca": ""}))
    with pytest.raises(redis.ConnectionError):
        sin_tls.ping()
    otra = _ca_y_servidor(tmp_path / "otra", "otra ca")
    with pytest.raises(redis.ConnectionError):
        redisdb.conectar(SimpleNamespace(**{**vars(config), "tls_ca": str(otra)})).ping()


def test_rabbitmq_solo_por_tls(tmp_path, contenedor):
    ca = _ca_y_servidor(tmp_path / "certs")
    certs = ca.parent
    conf = tmp_path / "rabbitmq.conf"
    conf.write_text("listeners.tcp = none\nlisteners.ssl.default = 5671\n"
                    "ssl_options.cacertfile = /tls/ca.crt\nssl_options.certfile = /tls/tls.crt\n"
                    "ssl_options.keyfile = /tls/tls.key\nssl_options.verify = verify_none\n"
                    "ssl_options.fail_if_no_peer_cert = false\n"
                    "default_user = prueba\ndefault_pass = " + CLAVE + "\nloopback_users = none\n")
    conf.chmod(0o644)
    puerto = _puerto_libre()
    contenedor("-p", f"127.0.0.1:{puerto}:5671", "-v", f"{certs}:/tls:ro",
               "-v", f"{conf}:/etc/rabbitmq/conf.d/90-tls.conf:ro", RABBIT_IMAGEN)
    config = SimpleNamespace(rabbit_host="localhost", rabbit_puerto=puerto, rabbit_vhost="/",
                             rabbit_usuario="prueba", rabbit_clave=CLAVE, rabbit_prefetch=1, tls_ca=str(ca))
    publicador, consumidor = Rabbit(config, ["bc125"]), Rabbit(config, ["bc125"])
    _esperar(publicador._abrir, segundos=120)
    recibidos = []
    hilo = threading.Thread(target=consumidor.consumir, args=("bc125", recibidos.append), daemon=True)
    hilo.start()
    publicador.publicar("bc125", {"tls": True})
    fin = time.monotonic() + 15
    while not recibidos and time.monotonic() < fin:
        time.sleep(0.1)
    consumidor.detener()
    publicador.detener()
    assert recibidos == [{"tls": True}]

    # Con otra CA, el certificado de RabbitMQ no se acepta.
    otra = _ca_y_servidor(tmp_path / "otra", "otra ca")
    with pytest.raises(ERRORES):
        Rabbit(SimpleNamespace(**{**vars(config), "tls_ca": str(otra)}))._abrir()
