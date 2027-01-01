# -*- coding: utf-8 -*-
"""
Synchronisation IG -> Firebase, cote VPS (sans navigateur).

Portage fidele de syncFromIG() du dashboard : meme API IG, meme conversion,
meme logique de fusion et memes noeuds Firebase, pour que le resultat soit
identique a un clic sur le bouton "Synchroniser IG".

  1. login IG            -> CST + X-SECURITY-TOKEN
  2. lastDataUpdate      -> date de depart (avec 1 jour de marge)
  3. /history/transactions
  4. conversion          -> trades / dividendes / depots / frais
  5. fusion              -> deduplication par reference IG + heure et niveau d'ouverture
  6. ecriture Firebase   -> trades, dividends, deposits, fees, lastDataUpdate

Identifiants : dans ig_config.json a cote de ce script (JAMAIS dans le code,
JAMAIS dans git). Voir ig_config.example.json.

Usage :
    python ig_sync.py            # incremental (depuis la derniere synchro)
    python ig_sync.py --full     # tout l'historique depuis le 01/01/2026
    python ig_sync.py --dry-run  # affiche ce qui serait ecrit, sans ecrire
    python ig_sync.py --si-cloture  # ne synchronise QUE si une position vient de se fermer

Mode --si-cloture (tache IGSyncCloture, toutes les 5 min depuis le 01/10/2026) : lit seulement
Firebase (dashboard/pontLive, que le pont IG reecrit a chaque fermeture de position) et ne contacte
IG que si une fermeture n'a pas encore ete synchronisee : deux appels IG par trade clos, pas plus.
La cle IG est partagee avec le pont, qui interroge deja IG toutes les 2 s : on ne l'encombre pas.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import struct
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

from firebase_push import get as fb_get
from firebase_push import push as fb_push

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(HERE, 'ig_config.json')
DEFAULT_BASE = 'https://api.ig.com/gateway/deal'


def log(msg):
    print('[%s] %s' % (datetime.now().strftime('%H:%M:%S'), msg), flush=True)


def load_config():
    if not os.path.exists(CONFIG):
        log('ERREUR : %s introuvable.' % CONFIG)
        log('Copie ig_config.example.json en ig_config.json et renseigne tes identifiants IG.')
        sys.exit(1)
    with open(CONFIG, 'r', encoding='utf-8') as f:
        cfg = json.load(f)
    for k in ('apiKey', 'username', 'password'):
        if not cfg.get(k):
            log('ERREUR : champ "%s" manquant ou vide dans ig_config.json' % k)
            sys.exit(1)
    cfg.setdefault('apiBase', DEFAULT_BASE)
    return cfg


def ig_request(base, path, method, headers, body=None):
    """Retourne (headers_minuscules, json). Leve une exception sur erreur."""
    url = base + path
    data = json.dumps(body).encode('utf-8') if body is not None else None
    h = {'Accept': 'application/json; charset=UTF-8'}
    h.update(headers or {})
    if data is not None:
        h['Content-Type'] = 'application/json'
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            payload = json.loads(r.read().decode('utf-8') or '{}')
            hdrs = {k.lower(): v for k, v in r.headers.items()}
            return hdrs, payload
    except urllib.error.HTTPError as e:
        raw = e.read().decode('utf-8', 'replace')
        try:
            code = json.loads(raw).get('errorCode') or ('HTTP %s' % e.code)
        except Exception:
            code = 'HTTP %s' % e.code
        raise RuntimeError('IG %s %s -> %s' % (method, path, code))


# ------------------------------------------------- double authentification IG
# Optionnelle (19/10/2026). Avec la double authentification activee, l'API IG du compte reel exige le code
# a 6 chiffres colle au mot de passe. On le calcule (TOTP RFC 6238, comme l'appli d'authentification) a partir
# de la cle secrete affichee par IG a l'activation : variable IG_TOTP_SECRET (celle du pont), sinon
# ig_config.json "totpSecret". Sans cle : mot de passe seul, comme avant.
def ig_totp(secret, t=None, step=30, digits=6):
    cle = re.sub(r'[\s-]', '', secret).upper()
    cle = base64.b32decode(cle + '=' * (-len(cle) % 8))
    h = hmac.new(cle, struct.pack('>Q', int((time.time() if t is None else t) // step)), hashlib.sha1).digest()
    o = h[-1] & 0x0F
    return str((struct.unpack('>I', h[o:o + 4])[0] & 0x7FFFFFFF) % (10 ** digits)).zfill(digits)


def ig_login(cfg):
    """POST /session. Avec cle : un 2e essai sur le code suivant si le premier est refuse
    (code deja utilise par le pont dans la meme demi-minute, horloge limite), jamais plus."""
    secret = (os.environ.get('IG_TOTP_SECRET') or cfg.get('totpSecret') or '').strip()
    essais = 2 if secret else 1
    for i in range(essais):
        pwd = cfg['password']
        if secret:
            reste = 30 - time.time() % 30
            if reste < 3:
                time.sleep(reste + 0.5)
            pwd += ig_totp(secret)
        try:
            return ig_request(cfg['apiBase'], '/session', 'POST',
                              {'X-IG-API-KEY': cfg['apiKey'], 'Version': '2'},
                              {'identifier': cfg['username'], 'password': pwd})
        except RuntimeError as e:
            refus = re.search(r'invalid-details|error\.security\.', str(e))
            if refus and i + 1 < essais:
                log('IG refuse le code de double authentification, essai avec le code suivant...')
                time.sleep(30 - time.time() % 30 + 1)
                continue
            if refus:
                raise RuntimeError('%s : %s' % (e, 'verifier la cle IG_TOTP_SECRET et l heure du VPS' if secret
                                                else 'si la double authentification IG est activee, renseigner IG_TOTP_SECRET'))
            raise


# ---------------------------------------------------------------- conversion
def parse_ig_pl(pl):
    """Portage de parseIgPL : ne garde que chiffres, point et signe."""
    if not pl:
        return 0.0
    cleaned = re.sub(r'[^0-9.\-]', '', str(pl))
    try:
        return float(cleaned)
    except ValueError:
        return 0.0


def map_market_name(name):
    """Portage de mapMarketName."""
    n = (name or '').lower()
    if 'us tech 100' in n or 'nasdaq' in n:
        return 'NASDAQ'
    if 'allemagne 40' in n or 'germany 40' in n or 'dax' in n:
        return 'DAX'
    return name


RE_FINANCEMENT = re.compile(r'int[eé]r[eê]t\s+(de\s+)?financement', re.I)


def convert_ig_transactions(txs):
    """Portage de convertIgTransactions."""
    trades, dividends, deposits, fees = [], [], [], []
    for tx in txs:
        amount = parse_ig_pl(tx.get('profitAndLoss'))
        date_utc = tx.get('dateUtc') or tx.get('date') or ''
        if not date_utc or len(date_utc) < 10:
            continue
        date_str = date_utc[:10]
        ref = tx.get('reference') or ''
        tx_type = (tx.get('transactionType') or '').upper()
        market = tx.get('instrumentName') or ''

        if tx_type in ('DEPO', 'DEPOSIT'):
            if RE_FINANCEMENT.search(market):
                dividends.append({'date': date_str, 'amount': amount, 'ref': ref, 'market': market})
            else:
                deposits.append({'date': date_str, 'amount': amount, 'ref': ref})
            continue
        if tx_type == 'DIVIDEND':
            dividends.append({'date': date_str, 'amount': amount, 'ref': ref, 'market': market})
            continue
        if tx_type not in ('ORDRE', 'TRADE', 'DEAL'):
            fees.append({'date': date_str, 'amount': amount, 'ref': ref, 'type': tx_type, 'market': market})
            continue

        def num(v):
            if v in (None, '', '-'):
                return 0.0
            try:
                return float(v)
            except (TypeError, ValueError):
                return 0.0

        symbol = map_market_name(market)
        open_date = tx.get('openDateUtc') or ''
        trade_date = open_date[:10] if len(open_date) >= 10 else date_str
        trades.append([trade_date, symbol, amount, ref, num(tx.get('size')),
                       num(tx.get('openLevel')), num(tx.get('closeLevel')), open_date, date_utc])
    return {'trades': trades, 'dividends': dividends, 'deposits': deposits, 'fees': fees}


def trade_key(t):
    """Portage de tradeKey : reference IG + heure et niveau d'OUVERTURE, sinon date|symbole|gain.
    La reference seule ne suffit pas (01/01/2027) : un ordre qui ferme plusieurs positions d'un coup leur donne la
    MEME reference, et seule la premiere etait gardee (six trades perdus en novembre et decembre 2026)."""
    if t[3]:
        return '%s|%s|%.2f' % (t[3], t[7], float(t[5])) if t[7] and t[5] else t[3]
    sym = re.sub(r'\s+', ' ', str(t[1]).strip()).lower()
    return '%s|%s|%.2f' % (t[0], sym, t[2])


def merge_trades(trades, incoming):
    """Ajoute a `trades` les trades absents. Renvoie (nouveaux, mis a jour, doublons). La reference seule ne sert a
    rapprocher deux trades que si l'un des deux n'a pas son heure d'ouverture (vieux export)."""
    by_key, by_ref = {}, {}
    for t in trades:
        by_key[trade_key(t)] = t
        if t[3]:
            by_ref.setdefault(t[3], t)
    new_count = updated = dup = 0
    for t in incoming:
        k = trade_key(t)
        cur = by_key.get(k)
        if cur is None and t[3]:
            r = by_ref.get(t[3])
            if r is not None and (k == t[3] or trade_key(r) == t[3]):
                cur = r
        if cur is None:
            trades.append(t)
            by_key[k] = t
            new_count += 1
        elif cur[0] != t[0]:
            cur[0] = t[0]
            updated += 1
        else:
            dup += 1
    return new_count, updated, dup


# ------------------------------------------------------------ lecture Firebase
def as_list(v):
    if not v:
        return []
    return v if isinstance(v, list) else list(v.values())


TRADE_FIELDS = ('date', 'symbol', 'gain', 'ref', 'size', 'openLevel', 'closeLevel', 'openDate', 'closeDate')


def trade_to_row(t):
    return [t.get('date'), t.get('symbol'), t.get('gain'), t.get('ref') or '', t.get('size') or 0,
            t.get('openLevel') or 0, t.get('closeLevel') or 0, t.get('openDate') or '', t.get('closeDate') or '']


def row_to_trade(r):
    return dict(zip(TRADE_FIELDS, [r[0], r[1], r[2], r[3] or '', r[4] or 0, r[5] or 0, r[6] or 0, r[7] or '', r[8] or '']))


# ------------------------------------------------------------------------ main
def run(cfg, db, full, dry):
    # 1. connexion IG
    log('Connexion a IG...')
    hdrs, _ = ig_login(cfg)
    cst, token = hdrs.get('cst'), hdrs.get('x-security-token')
    if not cst or not token:
        log('ERREUR : IG n a pas renvoye de jeton de session.')
        sys.exit(1)
    log('Connecte.')

    # 2. fenetre de recuperation (meme regle que le dashboard)
    now = datetime.now(timezone.utc)
    if full:
        frm = datetime(2026, 1, 1, tzinfo=timezone.utc)
    else:
        last = fb_get(db, 'lastDataUpdate')
        if isinstance(last, (int, float)) and last > 0:
            frm = datetime.fromtimestamp(last / 1000.0, tz=timezone.utc)
        else:
            frm = now - timedelta(days=3)
        frm = frm - timedelta(days=1)   # 1 jour de marge
    from_str = frm.strftime('%Y-%m-%d') + 'T00:00:00'
    to_str = now.strftime('%Y-%m-%d') + 'T23:59:59'
    log('Transactions du %s au %s' % (from_str[:10], to_str[:10]))

    # 3. transactions
    _, body = ig_request(cfg['apiBase'],
                         '/history/transactions?from=%s&to=%s&type=ALL&pageSize=500' % (from_str, to_str),
                         'GET',
                         {'X-IG-API-KEY': cfg['apiKey'], 'CST': cst, 'X-SECURITY-TOKEN': token, 'Version': '2'})
    txs = body.get('transactions') or []
    log('%d transaction(s) recuperee(s).' % len(txs))
    if not txs:
        log('Rien a fusionner, arret.')
        return 'Aucune transaction IG sur la periode.'

    # 4. conversion
    data = convert_ig_transactions(txs)
    log('Converties : %d trade(s), %d dividende(s), %d depot(s), %d frais.'
        % (len(data['trades']), len(data['dividends']), len(data['deposits']), len(data['fees'])))

    # 5. fusion avec l existant (portage de mergeIgData)
    trades = [trade_to_row(t) for t in as_list(fb_get(db, 'trades'))]
    dividends = as_list(fb_get(db, 'dividends'))
    deposits = as_list(fb_get(db, 'deposits'))
    fees = as_list(fb_get(db, 'fees'))
    log('Existant : %d trades, %d dividendes, %d depots, %d frais.'
        % (len(trades), len(dividends), len(deposits), len(fees)))

    new_count, updated, dup = merge_trades(trades, data['trades'])
    trades.sort(key=lambda t: (t[0] or ''), reverse=True)

    div_refs = {d.get('ref') for d in dividends}
    new_divs = [d for d in data['dividends'] if d['ref'] not in div_refs]
    incoming_div_refs = {d['ref'] for d in data['dividends']}
    deposits = [d for d in deposits if d.get('ref') not in incoming_div_refs]
    dividends = dividends + new_divs

    dep_refs = {d.get('ref') for d in deposits}
    new_deps = [d for d in data['deposits'] if d['ref'] not in dep_refs]
    deposits = deposits + new_deps

    fee_refs = {f.get('ref') for f in fees}
    new_fees = [f for f in data['fees'] if f['ref'] not in fee_refs]
    fees = fees + new_fees

    msg = ('%d nouveau(x) trade(s), %d mis a jour, %d doublon(s) ignore(s), '
           '+%d dividende(s), +%d depot(s), +%d frais.'
           % (new_count, updated, dup, len(new_divs), len(new_deps), len(new_fees)))
    log('Fusion : ' + msg)

    if dry:
        log('--dry-run : aucune ecriture effectuee.')
        return msg
    if new_count == 0 and updated == 0 and not new_divs and not new_deps and not new_fees:
        log('Rien de nouveau, on n ecrit pas (evite de reecrire inutilement).')
        return msg

    # 6. ecriture (memes noeuds que le dashboard)
    fb_push(db, 'trades', [row_to_trade(r) for r in trades])
    fb_push(db, 'dividends', dividends)
    fb_push(db, 'deposits', deposits)
    fb_push(db, 'fees', fees)
    fb_push(db, 'lastDataUpdate', int(time.time() * 1000))
    log('Ecrit dans Firebase : %d trades, %d dividendes, %d depots, %d frais.'
        % (len(trades), len(dividends), len(deposits), len(fees)))
    return msg


# IG publie la transaction quelques secondes apres la fermeture : on resynchronise tant qu'aucune synchro
# n'a eu lieu au moins CLOTURE_REPRISE_MS apres la fermeture (soit deux passages au plus par trade).
CLOTURE_REPRISE_MS = 3 * 60 * 1000


def iso_ms(v):
    try:
        return int(datetime.fromisoformat(str(v)).timestamp() * 1000)
    except Exception:
        return None


def cloture_a_traiter(db):
    """Mode --si-cloture : une position s'est-elle fermee depuis la derniere synchro ?
    Ne lit QUE Firebase : aucun appel IG. Renvoie (a_faire, raison)."""
    live = fb_get(db, 'dashboard/pontLive')
    if not isinstance(live, dict) or not live.get('at'):
        return False, 'aucun signal du pont (dashboard/pontLive vide)'
    if live.get('positions'):
        return False, 'position encore ouverte'
    ferme = iso_ms(live['at'])
    if ferme is None:
        return False, 'horodatage du pont illisible : %r' % live.get('at')
    st = fb_get(db, 'igSyncStatus') or {}
    # Identifiants refuses : surtout ne pas reessayer toutes les 5 min (IG bloquerait le compte, partage avec
    # le pont). La synchro du soir retentera et la barre de sante du dashboard le signale deja en rouge.
    if st.get('ok') is False and re.search(r'invalid|security|api-key|authenticat|password', str(st.get('message') or ''), re.I):
        return False, 'derniere synchro refusee par IG (identifiants) : mode automatique suspendu'
    derniere = st.get('at') if isinstance(st.get('at'), (int, float)) else 0
    if derniere >= ferme + CLOTURE_REPRISE_MS:
        return False, 'fermeture du %s deja synchronisee' % str(live['at'])[:19]
    return True, 'fermeture du %s a synchroniser' % str(live['at'])[:19]


def write_status(db, ok, message):
    """Statut de la derniere synchro, lu par le dashboard pour ALERTER en cas d echec.

    Ecrit succes ET echec : sans ca, une cle API IG expiree passerait inapercue
    pendant des semaines, le dashboard continuant d afficher de vieilles donnees.
    """
    payload = {'ok': bool(ok), 'at': int(time.time() * 1000), 'message': str(message)[:400]}
    try:
        fb_push(db, 'igSyncStatus', payload)
        log('Statut ecrit (ok=%s).' % bool(ok))
    except Exception as e:
        log('(statut non ecrit : %s)' % e)


def main():
    full = '--full' in sys.argv
    dry = '--dry-run' in sys.argv
    si_cloture = '--si-cloture' in sys.argv
    cfg = load_config()
    db = os.environ.get('FIREBASE_DB_URL')
    if not db:
        log('ERREUR : variable d environnement FIREBASE_DB_URL manquante.')
        sys.exit(1)
    if si_cloture and not full:
        try:
            a_faire, raison = cloture_a_traiter(db)
        except Exception as e:
            log('Mode --si-cloture : lecture Firebase impossible (%s), on attend le prochain passage.' % e)
            return
        if not a_faire:
            log('Mode --si-cloture : rien a faire (%s).' % raison)
            return
        log('Mode --si-cloture : ' + raison)
    try:
        msg = run(cfg, db, full, dry)
    except Exception as e:
        log('ECHEC : %s' % e)
        if not dry:
            write_status(db, False, e)   # l echec DOIT etre trace
        sys.exit(1)
    if not dry:
        write_status(db, True, msg)


if __name__ == '__main__':
    main()
