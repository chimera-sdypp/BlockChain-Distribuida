"""Gráficos comparativos de las pruebas del Pilar 3 (BC-42), a partir de los CSV de cada una.

    python pilar3/pruebas/graficos.py            # todos los que tengan datos
    python pilar3/pruebas/graficos.py bulks gpu  # sólo esos

| Gráfico | Lee | Escribe |
|---|---|---|
| bulks | bulks/resultados.csv (17/11) y bulks/resultados-v010.csv (29/11) (BC-38) | resultados/bulks.png |
| prefijos | resultados/prefijos-{gpu,cpu}.csv (BC-39) | resultados/prefijos.png (grafico_prefijos.py) |
| fragmentos | resultados/fragmentos-{gpu,cpu,3gpu-v010}.csv (BC-40) | resultados/fragmentos.png |
| gpu | resultados/gpu-ciclos-{muestras,eventos,bloques}.csv (BC-41) | resultados/gpu-ciclos.png |
| desempeno | prefijos-*, fragmentos-gpu y potencia.csv (BC-39, 40, 59) y bulks/resultados.csv (BC-38) | resultados/desempeno.png |

Si falta el CSV de uno, lo saltea y lo avisa: se rehace cada gráfico al repetir su prueba.
"""

import csv
import statistics
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

AQUI = Path(__file__).parent
RESULTADOS = AQUI / "resultados"
FONDO, TEXTO, TEXTO_2, GRILLA = "#fcfcfb", "#0b0b0b", "#52514e", "#e4e3df"
AZUL, NARANJA, VERDE, VIOLETA, GRIS = "#2a78d6", "#eb6834", "#2e9e6a", "#8a5cc2", "#9a9893"


def leer(ruta):
    with open(ruta) as archivo:
        return list(csv.DictReader(archivo))


def estilo(ax, titulo, x, y):
    ax.set_facecolor(FONDO)
    ax.set_title(titulo, color=TEXTO, fontsize=10.5, loc="left")
    ax.set_xlabel(x, color=TEXTO_2)
    ax.set_ylabel(y, color=TEXTO_2)
    ax.grid(axis="y", color=GRILLA, linewidth=0.8)
    ax.tick_params(colors=TEXTO_2)
    for lado in ("top", "right"):
        ax.spines[lado].set_visible(False)
    for lado in ("left", "bottom"):
        ax.spines[lado].set_color(GRILLA)


def guardar(fig, nombre):
    fig.tight_layout()
    fig.savefig(RESULTADOS / nombre, facecolor=FONDO)
    plt.close(fig)
    print(RESULTADOS / nombre)


# La v0.10.2 (lotes que no se pierden al bajar réplicas del backend ni por esperar poco a Redis) llegó a GKE a esta
# hora: las corridas por cuenta de antes son con la v0.10.1.
V0102_DESDE = "2026-11-29T19:07"


def series_bulks():
    """Las corridas de BC-38 por versión: [(nombre, color, marcador, filas)] y las incompletas."""
    viejas = leer(AQUI / "bulks" / "resultados.csv")
    nuevas = leer(AQUI / "bulks" / "resultados-v010.csv")
    un_lote = [f for f in nuevas if int(f["tamano"]) <= int(f["lote"])]   # un solo lote: da igual cuántos VUs
    por_cuenta = [f for f in nuevas if int(f["tamano"]) > int(f["lote"]) and f["reparto"] == "por_cuenta"
                  and int(f["vus"]) > 1 and f["inicio"] >= V0102_DESDE]
    un_vu = [f for f in nuevas if int(f["tamano"]) > int(f["lote"]) and int(f["vus"]) == 1]
    series = [
        ("17/11 · contrato v2, 100 tx por bloque, 2 GPU", AZUL, "o", viejas),
        ("29/11 · v0.10.2, 1.000 tx por bloque, 3 GPU, un VU por cuenta", VERDE, "s", un_lote + por_cuenta),
        ("29/11 · v0.10, 1.000 tx por bloque, 3 GPU, 1 VU", VIOLETA, "^", un_vu),
    ]
    incompletas = [f for f in viejas + nuevas if f["completa"] != "si"]
    return [(n, c, m, [f for f in filas if f["completa"] == "si"]) for n, c, m, filas in series], incompletas


def bulks():
    """BC-38: latencia HTTP por lote y transacciones confirmadas por segundo, según el tamaño del bulk (17/11 y 29/11)."""
    series, incompletas = series_bulks()
    fig, (izq, der) = plt.subplots(1, 2, figsize=(13, 5.6), dpi=150)
    fig.patch.set_facecolor(FONDO)

    for (nombre, color, marcador, filas), corrimiento in zip(series, (-11, -3, 6)):
        por = defaultdict(list)
        for f in filas:
            por[int(f["tamano"])].append(f)
        tamanos = sorted(por)
        izq.plot(tamanos, [statistics.mean(float(f["p50_ms"]) / 1000 for f in por[t]) for t in tamanos],
                 color=color, marker=marcador, markersize=7, linewidth=2, label=nombre)
        ritmo = {t: [int(f["confirmadas"]) / float(f["segundos_confirmacion"]) for f in por[t]] for t in tamanos}
        medias = [statistics.mean(ritmo[t]) for t in tamanos]
        der.plot(tamanos, medias, color=color, marker=marcador, markersize=7, linewidth=2, label=nombre)
        for t in tamanos:
            der.scatter([t] * len(ritmo[t]), ritmo[t], color=color, alpha=0.3, s=18, linewidths=0)
        der.annotate(f"{medias[-1]:.0f}", (tamanos[-1], medias[-1]), textcoords="offset points",
                     xytext=(8, corrimiento), color=TEXTO_2, fontsize=8.5)
    if incompletas:
        der.scatter([int(f["tamano"]) for f in incompletas],
                    [int(f["confirmadas"]) / float(f["segundos_confirmacion"]) for f in incompletas],
                    marker="x", color=NARANJA, s=40, label="incompletas (lo que se confirmó): lotes en paralelo de una\n"
                                                         "cuenta (17/11) o lotes perdidos con la v0.10.1 (29/11)")
    izq.set_xscale("log")
    izq.set_yscale("log")
    estilo(izq, "Respuesta HTTP de cada lote de hasta 1.000 (p50)", "Transacciones del bulk", "Segundos")
    izq.legend(frameon=False, fontsize=8, loc="upper left")
    der.set_xscale("log")
    der.set_ylim(0, None)
    der.text(1, 58, "hasta 1.000 el bulk entra en una ventana del NCT (30 s):\nel ritmo lo pone la ventana, no el sistema",
             color=TEXTO_2, fontsize=8)
    estilo(der, "Transacciones confirmadas por segundo (prefijo 6 fijo)", "Transacciones del bulk", "tx/s")
    der.legend(frameon=False, fontsize=7.5, loc="upper left")
    guardar(fig, "bulks.png")


def prefijos():
    import grafico_prefijos
    grafico_prefijos.main()


def fragmentos():
    """BC-40: tiempo por bloque y rangos prestados según FRAGMENTO_PORCENTAJE."""
    series = [("18/11 · contrato v2, 3 GPU", AZUL, "o", RESULTADOS / "fragmentos-gpu.csv"),
              ("18/11 · CPU", NARANJA, "o", RESULTADOS / "fragmentos-cpu.csv"),
              ("29/11 · v0.10 (v4), 3 GPU", VERDE, "s", RESULTADOS / "fragmentos-3gpu-v010.csv")]
    series = [(n, c, m, r) for n, c, m, r in series if r.exists()]
    if not series:
        raise FileNotFoundError("resultados/fragmentos-*.csv")
    fig, (izq, der) = plt.subplots(1, 2, figsize=(13, 5.2), dpi=150)
    fig.patch.set_facecolor(FONDO)
    for nombre, color, marcador, ruta in series:
        por = defaultdict(list)
        for f in leer(ruta):
            if f["segundos"]:
                por[int(f["porcentaje"])].append(f)
        pcts = sorted(por)
        izq.plot(pcts, [statistics.mean(float(f["segundos"]) for f in por[p]) for p in pcts],
                 color=color, marker=marcador, markersize=7, linewidth=2, label=nombre)
        der.plot(pcts, [statistics.mean(int(f["prestados"]) for f in por[p]) for p in pcts],
                 color=color, marker=marcador, markersize=7, linewidth=2, label=f"{nombre}: prestados")
        der.plot(pcts, [statistics.mean(int(f["prestados_hasta_ganar"]) for f in por[p]) for p in pcts],
                 color=color, marker=marcador, markersize=6, linewidth=1.2, linestyle="--",
                 label=f"{nombre}: hasta el ganador")
    for ax in (izq, der):
        ax.set_xscale("log")
        ax.set_xticks([1, 5, 10, 25, 50], ["1 %", "5 %", "10 %", "25 %", "50 %"])
    estilo(izq, "Tiempo por bloque (prefijo 9, espacio 2^38, 5 bloques por punto)", "FRAGMENTO_PORCENTAJE (tamaño de cada rango)", "Segundos (media)")
    estilo(der, "Rangos prestados por bloque", "FRAGMENTO_PORCENTAJE (tamaño de cada rango)", "Rangos (media)")
    izq.legend(frameon=False, fontsize=9)
    der.legend(frameon=False, fontsize=9)
    guardar(fig, "fragmentos.png")


def gpu():
    """BC-41: una fila por ciclo con cuándo estuvo prendido cada componente y cuándo se confirmó cada
    bloque, según el tipo de minero que lo encontró."""
    muestras = leer(RESULTADOS / "gpu-ciclos-muestras.csv")
    eventos = leer(RESULTADOS / "gpu-ciclos-eventos.csv")
    bloques = leer(RESULTADOS / "gpu-ciclos-bloques.csv")
    ciclos = sorted({int(m["ciclo"]) for m in muestras})
    fig, ejes = plt.subplots(len(ciclos), 2, figsize=(13, 3.2 * len(ciclos)), dpi=150, squeeze=False,
                             gridspec_kw={"width_ratios": [1, 0.0001]})
    fig.patch.set_facecolor(FONDO)
    instante = lambda texto: datetime.fromisoformat(texto).timestamp()  # noqa: E731
    carriles = [("gpus_vivas", AZUL, "minero GPU vivo"), ("escalador", VIOLETA, "escalador (KEDA)"),
                ("vms", VERDE, "VM minero-cpu"), ("cpus_vivas", NARANJA, "minero CPU vivo")]
    for fila, ciclo in zip(ejes, ciclos):
        ax = fila[0]
        fila[1].set_visible(False)
        propias = [m for m in muestras if int(m["ciclo"]) == ciclo]
        t0 = instante(propias[0]["instante"]) - float(propias[0]["segundos"])
        x = [instante(m["instante"]) - t0 for m in propias]
        fin = x[-1] + 5
        for carril, (campo, color, nombre) in enumerate(carriles):
            y = len(carriles) - carril
            tramos, inicio = [], None
            for xi, m in zip(x, propias):
                if int(m[campo]) > 0 and inicio is None:
                    inicio = xi
                elif int(m[campo]) == 0 and inicio is not None:
                    tramos.append((inicio, xi - inicio))
                    inicio = None
            if inicio is not None:
                tramos.append((inicio, fin - inicio))
            ax.broken_barh(tramos, (y - 0.32, 0.64), facecolors=color)
        ax.set_yticks(range(len(carriles), -1, -1), [n for _, _, n in carriles] + ["bloques confirmados"])
        vuelta = next((instante(m["instante"]) - t0 - float(m["segundos"]) for m in propias if m["fase"] == "vuelta"),
                      None)
        if vuelta is not None:
            ax.axvline(0, color=TEXTO, linewidth=1)
            ax.axvline(vuelta, color=TEXTO, linewidth=1)
            ax.text(2, len(carriles) + 0.55, "se apaga la GPU", fontsize=8, color=TEXTO)
            ax.text(vuelta + 2, len(carriles) + 0.55, "vuelve la GPU", fontsize=8, color=TEXTO)
        for e in eventos:
            if int(e["ciclo"]) == ciclo and e["evento"] in ("alerta_disparada", "alerta_apagada"):
                xe = instante(e["instante"]) - t0
                ax.axvline(xe, color=GRIS, linewidth=0.8, linestyle=":")
                ax.text(xe + 2, 0.45, e["evento"].replace("_", " "), fontsize=7, color=TEXTO_2)
        # Los bloques, en un carril más, en el momento en que se confirmaron (timestamp de la tarea + minado)
        for tipo, color in (("gpu", AZUL), ("cpu", NARANJA)):
            sel = [b for b in bloques if int(b["ciclo"]) == ciclo and b["tipo"] == tipo and b["duracion"]]
            ax.scatter([instante(b["instante"]) + float(b["duracion"]) - t0 for b in sel], [0] * len(sel),
                       marker="|", s=260, linewidths=2.2, color=color, label=f"bloque minado por {tipo.upper()}")
        ax.set_ylim(-0.6, len(carriles) + 0.9)
        ax.set_xlim(-10, fin)
        estilo(ax, f"Ciclo {ciclo}", "Segundos desde que se apaga la GPU", "")
        ax.grid(axis="x", color=GRILLA, linewidth=0.8)
        if ciclo == ciclos[0]:
            ax.legend(frameon=False, fontsize=8, loc="upper right", bbox_to_anchor=(1.0, 1.3), ncol=2)
    guardar(fig, "gpu-ciclos.png")


# La potencia (suma de los bench) de cada corrida de BC-39 y BC-40, como la anota su README: el CSV no la guarda.
# potencia.csv (BC-59) sí la trae por fila.
POTENCIA_PREFIJOS = {"gpu": 3.01e9, "cpu": 3.8e6}   # RTX 4060 + T4; 3 VMs e2-highcpu-2
POTENCIA_FRAGMENTOS = 5.43e9                        # RTX 4060 + 2 T4
TX_POR_CAJA = 100                                   # el NCT, por bloque


def desempeno():
    """Comparativo entre pruebas: el tiempo por bloque contra lo que debería tardar sólo minar (BC-39, BC-40 y
    BC-59) y las transacciones por segundo confirmadas contra el techo que pone ese tiempo (BC-38)."""
    grupos = []  # (nombre, color, marcador, [(teórico, medido)])
    for tipo, color, nombre in (("gpu", AZUL, "prefijo 1 a 8, 2 GPU"), ("cpu", NARANJA, "prefijo 1 a 8, 3 VMs CPU")):
        por = defaultdict(list)
        for f in leer(RESULTADOS / f"prefijos-{tipo}.csv"):
            if f["segundos"]:
                por[int(f["prefijo"])].append(float(f["segundos"]))
        grupos.append((f"BC-39: {nombre}", color, "o",
                       [(16 ** p / POTENCIA_PREFIJOS[tipo], statistics.mean(s)) for p, s in sorted(por.items())]))
    # La columna potencia es la que calculó cada criterio; minan todos, así que cuenta la de la suma.
    filas = leer(RESULTADOS / "potencia.csv")
    total = max(float(f["potencia"]) for f in filas if f["criterio"] == "suma")
    por = defaultdict(list)
    for f in filas:
        por[int(f["prefijo"])].append(float(f["segundos"]))
    grupos.append(("BC-59: los 4 criterios de potencia, 3 GPU y 2 CPU", VIOLETA, "^",
                   [(16 ** p / total, statistics.mean(s)) for p, s in sorted(por.items())]))
    por = defaultdict(list)
    for f in leer(RESULTADOS / "fragmentos-gpu.csv"):
        if f["segundos"]:
            por[(int(f["porcentaje"]), int(f["prefijo"]))].append(float(f["segundos"]))
    grupos.append(("BC-40: prefijo 9, del 1 % al 50 %, 3 GPU", VERDE, "s",
                   [(16 ** p / POTENCIA_FRAGMENTOS, statistics.mean(s)) for (_, p), s in sorted(por.items())]))

    # El piso: los bloques en que minar lleva menos de 50 ms, o sea lo que tarda todo lo demás.
    piso = statistics.median(s for tipo in ("gpu", "cpu") for f in leer(RESULTADOS / f"prefijos-{tipo}.csv")
                             if f["segundos"] and 16 ** int(f["prefijo"]) / POTENCIA_PREFIJOS[tipo] < 0.05
                             for s in [float(f["segundos"])])

    fig, (izq, der) = plt.subplots(1, 2, figsize=(13, 5.4), dpi=150)
    fig.patch.set_facecolor(FONDO)
    x = [10 ** (e / 10) for e in range(-90, 41)]
    izq.plot(x, x, color=GRIS, linestyle=":", linewidth=1, label="sólo minar (16^p / potencia)")
    izq.plot(x, [piso + v for v in x], color=TEXTO_2, linewidth=1, label=f"piso del sistema ({piso:.2f} s) + minar".replace(".", ","))
    for nombre, color, marcador, pares in grupos:
        izq.plot([t for t, _ in pares], [m for _, m in pares], color=color, marker=marcador, linewidth=1.2,
                 markersize=6, label=nombre)
    izq.annotate("prefijo 8 en CPU: la solución está\ndentro de las 2^32 (ver BC-39)", (1130, 340),
                 textcoords="offset points", xytext=(-150, 18), fontsize=7.5, color=TEXTO_2,
                 arrowprops={"arrowstyle": "-", "color": GRIS})
    izq.set_xscale("log")
    izq.set_yscale("log")
    izq.set_xlim(1e-9, 1e4)
    izq.set_ylim(0.2, 3000)
    estilo(izq, "Tiempo por bloque: medido contra lo que tarda sólo minar", "Segundos de minado esperados",
           "Segundos por bloque (media)")
    izq.grid(axis="x", color=GRILLA, linewidth=0.8)
    izq.legend(frameon=False, fontsize=7.5, loc="upper left")

    filas = [f for f in leer(AQUI / "bulks" / "resultados.csv") if f["completa"] == "si"]
    por = defaultdict(list)
    for f in filas:
        por[int(f["tamano"])].append(int(f["tamano"]) / float(f["segundos_confirmacion"]))
    tamanos = sorted(por)
    for t in tamanos:
        der.scatter([t] * len(por[t]), por[t], color=AZUL, alpha=0.35, s=20, linewidths=0)
    der.plot(tamanos, [statistics.mean(por[t]) for t in tamanos], color=AZUL, marker="o", linewidth=2,
             label="BC-38: confirmadas por segundo (media)")
    techo = TX_POR_CAJA / piso
    der.axhline(techo, color=NARANJA, linestyle="--", linewidth=1.2)
    der.text(1.2, techo * 1.12, f"techo: {TX_POR_CAJA} tx por bloque / {piso:.2f} s = {techo:.0f} tx/s".replace(".", ","),
             color=NARANJA, fontsize=8)
    der.text(1.2, 0.012, "hasta 1.000: el bulk entra en una ventana del NCT (30 s)", color=TEXTO_2, fontsize=8)
    der.set_xscale("log")
    der.set_yscale("log")
    der.set_ylim(0.01, 400)
    estilo(der, "Transacciones confirmadas por segundo, según el tamaño del bulk", "Transacciones del bulk",
           "tx/s")
    der.legend(frameon=False, fontsize=8, loc="upper left")
    guardar(fig, "desempeno.png")


GRAFICOS = {"bulks": bulks, "prefijos": prefijos, "fragmentos": fragmentos, "gpu": gpu, "desempeno": desempeno}


def main():
    pedidos = sys.argv[1:] or list(GRAFICOS)
    for nombre in pedidos:
        try:
            GRAFICOS[nombre]()
        except FileNotFoundError as error:
            print(f"{nombre}: sin datos ({error.filename or error})")


if __name__ == "__main__":
    main()
