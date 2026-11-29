"""Conexión a Redis: directa o, si hay REDIS_SENTINELS, al primario que indique Sentinel.

Con TLS_CA, todo por TLS (BC-124): Sentinel y el primario presentan un certificado de esa CA y se verifica
el nombre (Sentinel anuncia el primario por su nombre en redis-headless, que está en el certificado)."""

import redis
from redis.sentinel import Sentinel


def opciones_tls(config):
    """Las opciones de redis-py para TLS con la CA de config.tls_ca ({} sin ella)."""
    if not getattr(config, "tls_ca", None):
        return {}
    return dict(ssl=True, ssl_ca_certs=config.tls_ca, ssl_cert_reqs="required", ssl_check_hostname=True)


def conectar(config):
    tls = opciones_tls(config)
    espera = getattr(config, "redis_timeout", 5)
    opciones = dict(password=config.redis_clave or None, decode_responses=True,
                    socket_timeout=espera, socket_connect_timeout=5, **tls)
    if not config.redis_sentinels:
        return redis.Redis(host=config.redis_host, port=config.redis_puerto, **opciones)
    # Sentinel dice cuál es el primario; si cambia, el pool se reconecta solo al nuevo.
    sentinel = Sentinel(config.redis_sentinels, socket_timeout=5,
                        sentinel_kwargs={"password": config.redis_clave or None, **tls})
    return sentinel.master_for(config.redis_master, **opciones)


def vivo(cliente):
    try:
        return cliente.ping()
    except redis.RedisError:
        return False
