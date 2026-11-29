// BC-38: manda un bulk de transacciones al backend, en lotes de hasta 1000 (POST /api/transacciones/lote).
//
//   k6 run -e BASE_URL=http://<Ingress> -e LOTES_ARCHIVO=lotes.json -e COLAS_ARCHIVO=colas.json bulk.js
//
// Las transacciones van firmadas por su origen y con su nonce, así que no se arman acá: las firma correr.py
// antes de medir y las deja en LOTES_ARCHIVO (una lista de lotes, cada uno de un solo origen). COLAS_ARCHIVO
// dice qué lotes manda cada VU y en qué orden (una lista de índices por VU): todos los lotes de un origen
// los manda el mismo VU, en orden de nonce. Así los VUs van en paralelo sin que un nonce llegue antes que
// el anterior de su cuenta, que el NCT rechazaría («nonce salteado»). Lo normal es correrlo desde
// correr.py, que además mide la confirmación y guarda el CSV.
// Variables: BASE_URL, LOTES_ARCHIVO, COLAS_ARCHIVO, CANTIDAD (para el resumen), MAX_DURACION (30m) y
// RESUMEN (archivo JSON con las métricas, para correr.py).

import http from 'k6/http';
import exec from 'k6/execution';
import { check } from 'k6';
import { SharedArray } from 'k6/data';
import { Counter } from 'k6/metrics';

const BASE = (__ENV.BASE_URL || 'http://localhost').replace(/\/+$/, '');
// Una sola copia en memoria para todos los VUS: con 100.000 transacciones son ~40 MB.
const LOTES_FIRMADOS = new SharedArray('lotes', () => JSON.parse(open(__ENV.LOTES_ARCHIVO)));
const LOTES = LOTES_FIRMADOS.length;
const COLAS = JSON.parse(open(__ENV.COLAS_ARCHIVO));
const CANTIDAD = parseInt(__ENV.CANTIDAD || '0', 10);
const VUS_REALES = COLAS.length;

export const options = {
    scenarios: {
        bulk: {
            // Cada VU recorre su cola: una iteración por lote. Las colas difieren en uno como mucho.
            executor: 'per-vu-iterations',
            vus: VUS_REALES,
            iterations: Math.max(...COLAS.map((c) => c.length)),
            maxDuration: __ENV.MAX_DURACION || '30m',
        },
    },
    summaryTrendStats: ['avg', 'min', 'med', 'max', 'p(50)', 'p(95)', 'p(99)'],
};

const aceptadas = new Counter('tx_aceptadas');
const rechazadas = new Counter('tx_no_aceptadas');

export default function () {
    const cola = COLAS[exec.vu.idInTest - 1];
    const n = cola[exec.vu.iterationInScenario];
    if (n === undefined) {
        return; // esta cola tenía un lote menos que la más larga
    }
    const txs = LOTES_FIRMADOS[n];
    const cuantas = txs.length;
    const respuesta = http.post(`${BASE}/api/transacciones/lote`, JSON.stringify(txs), {
        headers: { 'Content-Type': 'application/json' },
        tags: { name: 'lote' },
        timeout: '120s',
    });
    const ok = check(respuesta, { 'lote aceptado (202)': (r) => r.status === 202 });
    (ok ? aceptadas : rechazadas).add(cuantas);
    if (!ok) {
        // Un lote que falla deja un hueco de nonce en su cuenta: queda el motivo para el análisis.
        console.warn(`lote ${n} (VU ${exec.vu.idInTest}): HTTP ${respuesta.status} ${String(respuesta.body || respuesta.error).slice(0, 160)}`);
    }
}

export function handleSummary(data) {
    const salida = {};
    if (__ENV.RESUMEN) {
        salida[__ENV.RESUMEN] = JSON.stringify(data);
    }
    const d = data.metrics.http_req_duration.values;
    const lineas = [
        `bulk de ${CANTIDAD} tx en ${LOTES} lote(s), ${VUS_REALES} VU(s)`,
        `  latencia por lote: p50 ${d['p(50)'].toFixed(1)} ms · p95 ${d['p(95)'].toFixed(1)} ms · p99 ${d['p(99)'].toFixed(1)} ms`,
        `  pedidos: ${data.metrics.http_reqs.values.count} (${data.metrics.http_reqs.values.rate.toFixed(1)}/s) · ` +
            `fallidos: ${(100 * data.metrics.http_req_failed.values.rate).toFixed(1)} %`,
        '',
    ];
    salida.stdout = lineas.join('\n');
    return salida;
}
