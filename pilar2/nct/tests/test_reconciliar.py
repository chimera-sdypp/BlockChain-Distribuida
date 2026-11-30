"""BC-126: las «recibida» que perdieron su mensaje (los reintentos se agotaron con Redis caído) se vuelven a publicar."""

import time

from nct.tests.escenario import recibida


def recibidas(redis):
    return redis.zrange("tx:recibidas", 0, -1)


def ids_publicados(publicador):
    return [m["id"] for cola, m in publicador.publicados if cola == "transacciones"]


def test_una_recibida_vieja_con_la_cola_vacia_se_vuelve_a_publicar(armar, redis, publicador):
    nct = armar(reconciliar=60)
    nct.cargar_genesis()
    tx = recibida(redis, "alice", "bob", 10)

    assert nct.reconciliar() == []  # recién llegada: su mensaje puede estar en camino
    assert nct.reconciliar(ahora=time.time() + 61) == [tx["id"]]

    [(cola, mensaje)] = publicador.publicados
    assert (cola, mensaje) == ("transacciones", {"id": tx["id"]})
    assert nct.validar(mensaje) == "pendiente"
    assert recibidas(redis) == []


def test_con_mensajes_sin_entregar_en_la_cola_no_se_publica_nada(armar, redis, publicador):
    nct = armar(reconciliar=60)
    nct.cargar_genesis()
    recibida(redis, "alice", "bob", 10)
    publicador.sin_entregar = 5000  # un bulk que todavía no terminó de pasar: el mensaje puede estar ahí

    assert nct.reconciliar(ahora=time.time() + 61) == []
    assert publicador.publicados == []


def test_se_publica_una_vez_por_ventana_y_no_en_cada_tic(armar, redis, publicador):
    nct = armar(reconciliar=60)
    nct.cargar_genesis()
    tx = recibida(redis, "alice", "bob", 10)
    despues = time.time() + 61

    assert nct.reconciliar(ahora=despues) == [tx["id"]]
    assert nct.reconciliar(ahora=despues + 30) == []
    assert nct.reconciliar(ahora=despues + 61) == [tx["id"]]


def test_las_validadas_rechazadas_o_en_espera_salen_del_indice(armar, redis, publicador):
    nct = armar()
    nct.cargar_genesis()
    validada = recibida(redis, "alice", "bob", 10)
    rechazada = recibida(redis, "bob", "carol", 1000)
    adelantada = recibida(redis, "alice", "bob", 5, nonce=3)

    assert [nct.validar(tx) for tx in (validada, rechazada, adelantada)] == ["pendiente", "rechazada", "en_espera"]

    assert recibidas(redis) == []
    assert nct.reconciliar(ahora=time.time() + 3600) == []


def test_las_que_ya_no_estan_en_redis_se_sacan_del_indice(armar, redis, publicador):
    nct = armar(reconciliar=60)
    nct.cargar_genesis()
    tx = recibida(redis, "alice", "bob", 10)
    redis.delete(f"tx:{tx['id']}")  # el backend la borró porque no la pudo encolar

    assert nct.reconciliar(ahora=time.time() + 61) == []
    assert recibidas(redis) == [] and publicador.publicados == []


def test_la_que_se_perdio_destraba_a_la_siguiente_antes_de_que_venza(armar, redis, publicador):
    """El caso de la devolución: la primera se perdió y la segunda, del mismo origen, quedó esperando su nonce."""
    nct = armar(reconciliar=60, espera_nonce=120)
    nct.cargar_genesis()
    perdida, siguiente = recibida(redis, "alice", "bob", 10), recibida(redis, "alice", "bob", 20)
    assert nct.validar(siguiente) == "en_espera"

    [republicada] = nct.reconciliar(ahora=time.time() + 61)
    assert republicada == perdida["id"] and nct.vencer_espera(ahora=time.time() + 61) == []
    nct.validar({"id": republicada})

    assert [redis.hget(f"tx:{tx['id']}", "estado") for tx in (perdida, siguiente)] == ["pendiente", "pendiente"]


def test_el_tic_reconcilia_y_si_rabbitmq_falla_sigue_con_las_cajas(armar, redis, publicador, monkeypatch):
    nct = armar(reconciliar=0)
    nct.cargar_genesis()
    nct.validar(recibida(redis, "alice", "bob", 10))
    huerfana = recibida(redis, "bob", "carol", 5)
    time.sleep(0.01)

    def caido(cola):
        raise ConnectionError("RabbitMQ no responde")

    monkeypatch.setattr(publicador, "en_cola", caido)
    assert nct.tic()
    assert redis.llen("cajas") == 1  # la caja se cerró igual
    assert ids_publicados(publicador) == []

    monkeypatch.undo()
    redis.delete("ticker")
    assert nct.tic()
    assert ids_publicados(publicador) == [huerfana["id"]]
