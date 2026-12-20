"""Comprueba valpalmas.com desde fuera de España (los servidores de GitHub) y deja el resultado en estado.json.

Tres preguntas, para saber dónde está el fallo cuando la web no carga:
  1. ¿Funciona el servidor? La portada, un archivo del juego, la API con la base de datos (/api/salud) y la
     dirección de reserva valpalmas.pages.dev.
  2. ¿Qué direcciones (IP) da el DNS para valpalmas.com? (Cloudflare 1.1.1.1 y Google 8.8.8.8)
  3. ¿Hay bloqueo de LaLiga? Listas públicas de hayahora.futbol, una por operador.
  4. ¿Le va bien el juego a la gente? Errores del juego y visitas que no llegan a cargar en la última hora
     (/api/salud-juego, solo números).
La de «¿llega tu conexión?» la hace la página de estado en el navegador de quien la abre.

Uso: python3 comprobar.py anterior.json estado.json
"""
import json, re, sys, time, urllib.request
from datetime import datetime, timezone

WEB = 'https://valpalmas.com'
RESERVA = 'https://valpalmas.pages.dev'
OPERADORES = ['movistar', 'vodafone', 'orange', 'digi', 'masmovil']
AGENTE = 'valpalmas-estado/1.0 (GitHub Actions)'
HISTORIAL = 144  # 24 h a una comprobación cada 10 min
# Cloudflare da direcciones distintas según desde dónde se pregunte. Desde GitHub (EE. UU.) salen otras que
# desde España, así que al DNS de Google se le pide la respuesta para una red española (un bloque genérico de
# Telefónica) y además se miran siempre las que se han visto desde España (las que bloqueó LaLiga el 19-12-2026).
RED_ESPANA = '80.58.0.0/24'
VISTAS_EN_ESPANA = ['188.114.96.5', '188.114.97.5']
IP = re.compile(r'\b(?:\d{1,3}\.){3}\d{1,3}\b|\b[0-9a-f]{1,4}(?::[0-9a-f]{0,4}){2,7}\b', re.I)


def pedir(url, cabeceras=None, max_bytes=2_000_000):
    t0 = time.time()
    req = urllib.request.Request(url, headers={'User-Agent': AGENTE, **(cabeceras or {})})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            cuerpo = r.read(max_bytes)
            return {'codigo': r.status, 'ms': round((time.time() - t0) * 1000), 'cuerpo': cuerpo, 'cab': dict(r.headers)}
    except urllib.error.HTTPError as e:
        return {'codigo': e.code, 'ms': round((time.time() - t0) * 1000), 'cuerpo': b'', 'cab': {}, 'error': f'HTTP {e.code}'}
    except Exception as e:  # sin conexión, DNS, tiempo agotado…
        return {'codigo': 0, 'ms': round((time.time() - t0) * 1000), 'cuerpo': b'', 'cab': {}, 'error': type(e).__name__ + ': ' + str(e)[:120]}


def resumen(r, ok):
    return {'ok': ok, 'codigo': r['codigo'], 'ms': r['ms'], **({'error': r['error']} if 'error' in r and not ok else {})}


def comprobar_servidor():
    portada = pedir(WEB + '/')
    html = portada['cuerpo'].decode('utf-8', 'replace')
    s = {'web': resumen(portada, portada['codigo'] == 200 and 'Valpalmas' in html)}
    js = re.search(r'src="\.?(/assets/[^"]+\.js)"', html)
    if js:
        a = pedir(WEB + js.group(1), max_bytes=200_000)
        s['archivos'] = resumen(a, a['codigo'] == 200)
    else:
        s['archivos'] = {'ok': False, 'codigo': 0, 'ms': 0, 'error': 'no se encuentra el juego en la portada'}
    api = pedir(WEB + '/api/salud')
    try:
        bd = json.loads(api['cuerpo']).get('bd')
    except Exception:
        bd = None
    s['api'] = {**resumen(api, api['codigo'] == 200 and bd == 'ok'), 'bd': bd}
    reserva = pedir(RESERVA + '/')
    s['reserva'] = resumen(reserva, reserva['codigo'] == 200)
    return s


# Umbrales del juego (con lo visto en diciembre de 2026, lo normal es 0 errores propios y casi nadie sin cargar)
ERRORES_MAX = 3          # visitas con errores nuestros en la última hora
SIN_CARGAR_MIN = 3       # visitas que no llegaron a cargar…
SIN_CARGAR_PARTE = 0.3   # …y que además son al menos esta parte de las de esa hora


def comprobar_juego():
    r = pedir(WEB + '/api/salud-juego')
    try:
        d = json.loads(r['cuerpo'])
        e, c = d['errores'], d['carga']
    except Exception:
        return {'leido': False, 'ok': None}
    errores_mal = e['visitas'] >= ERRORES_MAX
    carga_mal = c['sinCargar'] >= SIN_CARGAR_MIN and c['sinCargar'] >= SIN_CARGAR_PARTE * max(1, c['visitas'])
    return {'leido': True, 'ok': not (errores_mal or carga_mal), 'errores': e, 'carga': c,
            'errores_mal': errores_mal, 'carga_mal': carga_mal}


def comprobar_dns():
    dns = {}
    for nombre, url in [('cloudflare', 'https://cloudflare-dns.com/dns-query?name=valpalmas.com&type=A'),
                        ('google', 'https://dns.google/resolve?name=valpalmas.com&type=A'),
                        ('google_espana', 'https://dns.google/resolve?name=valpalmas.com&type=A&edns_client_subnet=' + RED_ESPANA)]:
        r = pedir(url, {'Accept': 'application/dns-json'})
        try:
            dns[nombre] = sorted(a['data'] for a in json.loads(r['cuerpo']).get('Answer', []) if a.get('type') == 1)
        except Exception:
            dns[nombre] = []
    dns['vistas_en_espana'] = VISTAS_EN_ESPANA
    return dns


def comprobar_laliga(nuestras):
    ops, fecha = {}, None
    for op in OPERADORES:
        r = pedir(f'https://hayahora.futbol/estado/blocked-{op}.txt')
        if r['codigo'] != 200:
            ops[op] = {'ok': False, 'bloqueadas': None, 'nuestras': []}
            continue
        ips = set(IP.findall(r['cuerpo'].decode('utf-8', 'replace')))
        ops[op] = {'ok': True, 'bloqueadas': len(ips), 'nuestras': sorted(ips & nuestras)}
        fecha = fecha or r['cab'].get('Last-Modified') or r['cab'].get('last-modified')
    leidas = [o for o in ops.values() if o['ok']]
    return {
        'leido': bool(leidas),
        'activo': any(o['bloqueadas'] for o in leidas),
        'nos_afecta': any(o['nuestras'] for o in leidas),
        'fuente_actualizada': fecha,
        'operadores': ops,
    }


def main(anterior_ruta, salida):
    try:
        anterior = json.load(open(anterior_ruta))
    except Exception:
        anterior = {}
    ahora = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    servidor = comprobar_servidor()
    dns = comprobar_dns()
    laliga = comprobar_laliga(set().union(*dns.values()))
    juego = comprobar_juego()
    va = servidor['web']['ok'] and servidor['api']['ok']
    # «caída» solo si falla dos veces seguidas (un tropiezo suelto no avisa)
    fallos = 0 if va else (anterior.get('fallos_seguidos', 0) + 1)
    fallos_juego = (anterior.get('fallos_juego_seguidos', 0) + 1) if juego['ok'] is False else 0
    historial = (anterior.get('historial') or [])[-(HISTORIAL - 1):] + [{
        't': ahora, 'web': servidor['web']['ok'], 'api': servidor['api']['ok'],
        'laliga': laliga['activo'], 'nos_afecta': laliga['nos_afecta'], 'ms': servidor['web']['ms'], 'juego': juego['ok'],
    }]
    estado = {'t': ahora, 'servidor': servidor, 'dns': dns, 'laliga': laliga, 'juego': juego,
              'fallos_seguidos': fallos, 'caida': fallos >= 2,
              'fallos_juego_seguidos': fallos_juego, 'juego_mal': fallos_juego >= 2, 'historial': historial}
    json.dump(estado, open(salida, 'w'), ensure_ascii=False, indent=1)
    print(json.dumps({k: estado[k] for k in ('t', 'caida', 'fallos_seguidos', 'juego_mal')}), 'juego:', juego,
          {k: v['ok'] for k, v in servidor.items()}, 'LaLiga:', laliga['activo'], 'nos afecta:', laliga['nos_afecta'], dns)


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
