# Test de l'historique annuel (yahoo.fundamentals_history). Aucun reseau : reponses Yahoo simulees,
# avec les vrais chiffres releves le 10/12/2026, jour ou Yahoo ne publiait plus ni le chiffre
# d'affaires total ni le nombre moyen d'actions.
#   python Screener_Engine/ibkr_vps/test_yahoo_history.py
import calendar
import datetime as dt
import io
import contextlib
from yahoo import Yahoo

p = f = 0


def ok(cond, msg):
    global p, f
    if cond:
        p += 1
    else:
        f += 1
        print('  ECHEC:', msg)


def proche(a, b, tol=0.01):
    return a is not None and b is not None and abs(a - b) <= tol * abs(b)


def ts(d):
    return calendar.timegm(dt.datetime.strptime(d, '%Y-%m-%d').timetuple())


class Faux(Yahoo):
    """Yahoo sans reseau. series = {cle: {date: valeur}}, cours = {date: cloture}, fiche = quoteSummary."""
    def __init__(self, series, cours=None, ccy='USD', ccy_cours='USD', fiche=None, panne=(), taux=None):
        self.taux = taux
        self.series, self.cours, self.ccy, self.ccy_cours = series, cours or {}, ccy, ccy_cours
        self.fiche, self.panne, self.appels, self.pause = fiche or {}, panne, [], 0

    def _get(self, url, retry=1):
        self.appels.append(url)
        for bout in self.panne:
            if bout in url:
                raise RuntimeError('HTTP 500 simule')
        if 'fundamentals-timeseries' in url:
            demandes = url.split('type=')[1].split('&')[0].split(',')
            return {'timeseries': {'result': [
                {'meta': {'type': [k]}, k: [{'asOfDate': d, 'currencyCode': self.ccy, 'reportedValue': {'raw': v}}
                                            for d, v in self.series.get(k, {}).items()]}
                if k in self.series else {'meta': {'type': [k]}} for k in demandes]}}
        if '/chart/' in url:
            pts = (self.taux or {d: 1 / 30.0 for d in self.cours}) if '=X' in url else self.cours
            return {'chart': {'result': [{'meta': {'currency': self.ccy_cours}, 'timestamp': [ts(d) for d in pts],
                                          'indicators': {'quote': [{'close': list(pts.values())}]}}]}}
        if 'quoteSummary' in url:
            fi = self.fiche
            return {'quoteSummary': {'result': [{
                'price': {'currency': self.ccy_cours},
                'defaultKeyStatistics': {'sharesOutstanding': {'raw': fi.get('so')},
                                         'lastSplitDate': {'raw': ts(fi['division'])} if fi.get('division') else {},
                                         'impliedSharesOutstanding': {'raw': fi.get('iso')}}}]}}
        raise AssertionError('appel inattendu : ' + url)


def lance(y, sym='X'):
    with contextlib.redirect_stdout(io.StringIO()) as s:
        r = y.fundamentals_history(sym) or {}
    return r, s.getvalue()


def serie(dates, vals):
    return dict(zip(dates, vals))


D = ['2022-12-31', '2023-12-31', '2024-12-31', '2025-12-31']
J = ['2023-06-30', '2024-06-30', '2025-06-30', '2026-06-30']

GOOGL = {
    'annualGrossProfit': serie(D, [156.633e9, 174.062e9, 203.712e9, 240.301e9]),
    'annualCostOfRevenue': serie(D, [126.203e9, 133.332e9, 146.306e9, 162.535e9]),
    'annualOperatingRevenue': serie(D, [282.836e9, 307.394e9, 350.018e9, 402.836e9]),
    'annualOrdinarySharesNumber': serie(D, [12849e6, 12460e6, 12211e6, 12088e6]),
    'annualNetIncome': serie(D, [59.972e9, 73.795e9, 100.118e9, 132.170e9]),
    'annualFreeCashFlow': serie(D, [60.0e9, 69.5e9, 72.8e9, 73.3e9]),
    'annualEBIT': serie(D, [71.7e9, 86.0e9, 119.0e9, 158.0e9]),
    'annualInvestedCapital': serie(D, [270e9, 295e9, 335e9, 460e9]),
}
PX_GOOGL = serie(D, [88.2, 139.7, 189.3, 313.0])
F_GOOGL = {'iso': 12294e6, 'so': 5888e6}   # « so » = classe A seule : ne doit pas tromper le calcul

# 1. Fonctionnement normal : Yahoo publie tout -> series officielles, aucun appel de secours
normal = dict(GOOGL, annualTotalRevenue=serie(D, [282.836e9, 307.394e9, 350.018e9, 402.836e9]),
              annualDilutedAverageShares=serie(D, [13159e6, 12722e6, 12447e6, 12230e6]))
y = Faux(normal, PX_GOOGL, fiche=F_GOOGL)
r, _ = lance(y)
pe_normal = r.get('avgPe')
ok(r.get('revCagr') == 0.1251 and r.get('revYears') == 4, 'normal : revCagr %s' % r.get('revCagr'))
ok(r.get('sharesChange') == -0.0706 and r.get('buyback') is True, 'normal : rachats sur la moyenne diluee')
ok(r.get('hist', {}).get('eps', [None])[0] == 4.5575, 'normal : BPA sur la moyenne diluee')
ok('sharesSrc' not in r.get('hist', {}), 'normal : pas de mention d\'approximation')
ok(not any('quoteSummary' in u for u in y.appels), 'normal : aucun appel supplementaire')
ok('histErr' not in r, 'normal : pas de message d\'erreur')

# 2. La panne : ni CA total ni nombre moyen d'actions. Temoins d'avant la panne (13/08/2026) :
#    revCagr 12,5 %, rachats -7,1 %.
r, _ = lance(Faux(GOOGL, PX_GOOGL, fiche=F_GOOGL))
ok(r.get('revCagr') == 0.1251, 'panne : CA = marge brute + cout des ventes (obtenu %s)' % r.get('revCagr'))
ok(r.get('sharesChange') == -0.0592 and r.get('buyback') is True, 'panne : rachats (obtenu %s)' % r.get('sharesChange'))
ok(proche(r.get('avgPe'), pe_normal, 0.03), 'panne : PER moyen a moins de 3 %% du normal (%s contre %s)' % (r.get('avgPe'), pe_normal))
h = r.get('hist', {})
ok(h.get('years') == ['2022', '2023', '2024', '2025'], 'panne : quatre exercices')
ok(all(k in h and None not in h[k] for k in ('revenue', 'fcf', 'roic', 'eps', 'pe')), 'panne : historique complet')
ok(h.get('sharesSrc') == 'fin', 'panne : approximation du nombre d\'actions signalee')

# 3. Nombre d'actions introuvable partout : le ROIC, le CA et le FCF restent (c'est le plantage du 10/12/2026)
sans = {k: v for k, v in GOOGL.items() if k != 'annualOrdinarySharesNumber'}
r, _ = lance(Faux(sans, PX_GOOGL, fiche=F_GOOGL))
h = r.get('hist', {})
ok('roic' in h and 'fcf' in h and 'revenue' in h, 'sans actions : ROIC, FCF et CA conserves')
ok('eps' not in h and 'pe' not in h and 'sharesChange' not in r, 'sans actions : ni BPA ni PER inventes')

# 4. Cours indisponible : l'historique reste, sans PER
r, _ = lance(Faux(GOOGL, PX_GOOGL, fiche=F_GOOGL, panne=('/chart/',)))
ok('roic' in r.get('hist', {}) and 'eps' in r.get('hist', {}) and 'pe' not in r.get('hist', {}), 'cours en panne : seul le PER manque')

# 5. Certificat americain (TSM, 1 pour 5) : BPA par certificat. Temoin du 24/09/2026 : 191,47 ... 327,34 TWD
TSM = {'annualNetIncome': serie(D, [992.9234e9, 851.74e9, 1158.3802e9, 1697.604e9]),
       'annualGrossProfit': serie(D, [1348.3548e9, 1175.1106e9, 1624.3536e9, 2281.294e9]),
       'annualCostOfRevenue': serie(D, [915.5365e9, 986.6252e9, 1269.9541e9, 1527.7603e9]),
       'annualOrdinarySharesNumber': serie(D, [25930380458, 25932070992, 25932733242, 25932524521])}
r, _ = lance(Faux(TSM, serie(D, [74.5, 104.0, 197.5, 303.9]), ccy='TWD',
                  fiche={'iso': 5186472994, 'so': 5186472994}))
eps, pe = r.get('hist', {}).get('eps', []), r.get('hist', {}).get('pe', [])
ok(len(eps) == 4 and proche(eps[0], 191.47) and proche(eps[3], 327.34), 'TSM : BPA par certificat (obtenu %s)' % eps)
ok(len(pe) == 4 and 8 < pe[0] < 40, 'TSM : PER converti en dollars (obtenu %s)' % pe)
ok(len(pe) == 4 and proche(r.get('avgPe'), sum(pe) / 4, 0.002), 'TSM : PER moyen = moyenne des exercices (obtenu %s)' % r.get('avgPe'))
ok(r.get('sharesChange') == 0.0001 and r.get('buyback') is False, 'TSM : la variation des actions ignore le ratio du certificat')

# 6. Division d'actions 8 pour 1 du 20/11/2026 pas encore repercutee par Yahoo, et deux exercices sans
#    nombre d'actions (SNDK, scindee de WDC) : le BPA de milieu de cycle a besoin des pertes passees.
SNDK = {'annualNetIncome': serie(J, [-2143e6, -672e6, -1641e6, 11433e6]),
        'annualGrossProfit': serie(J, [430e6, 1072e6, 2212e6, 14472e6]),
        'annualCostOfRevenue': serie(J, [5656e6, 5591e6, 5143e6, 5776e6]),
        'annualOrdinarySharesNumber': {'2025-06-30': 146e6, '2026-06-30': 146e6}}
r, _ = lance(Faux(SNDK, {'2025-06-30': 5.9, '2026-06-30': 180.0}, fiche={'iso': 1138314920, 'so': 1138314920, 'division': '2026-11-20'}))
eps = r.get('hist', {}).get('eps', [])
ok(len(eps) == 4 and None not in eps, 'SNDK : BPA sur les quatre exercices (obtenu %s)' % eps)
ok(len(eps) == 4 and proche(eps[3], 11433e6 / 1138.3e6) and proche(eps[0], -2143e6 / 1138.3e6), 'SNDK : BPA en actions d\'aujourd\'hui (obtenu %s)' % eps)
ok(r.get('sharesChange') == 0.0, 'SNDK : variation calculee sur les seuls exercices publies')

# 7. Deux classes dont une non cotee (IBKR) : le resultat net publie revient a la seule classe cotee
IBKR = {'annualNetIncome': serie(D, [380e6, 600e6, 755e6, 984e6]),
        'annualGrossProfit': serie(D, [3414e6, 6874e6, 8295e6, 9176e6]),
        'annualCostOfRevenue': serie(D, [778e6, 913e6, 1021e6, 1046e6]),
        'annualOrdinarySharesNumber': serie(D, [411551312, 428183976, 435618852, 445414116])}
r, _ = lance(Faux(IBKR, serie(D, [18.1, 20.7, 44.2, 64.0]), fiche={'iso': 1703841215, 'so': 453103399}))
ok(proche((r.get('hist', {}).get('eps') or [None])[-1], 984 / 445.414), 'IBKR : BPA sur la classe cotee')

# 8. Banque sans marge brute (NU). Temoin du 14/08/2026 : 52,93 %/an
NU = {'annualNetIncome': serie(D, [-364.6e6, 1030.5e6, 1972.1e6, 2869.6e6]),
      'annualOperatingRevenue': serie(D, [2.971196e9, 5.632184e9, 8.269605e9, 10.626855e9]),
      'annualOrdinarySharesNumber': serie(D, [4694e6, 4766e6, 4818e6, 4857e6])}
r, _ = lance(Faux(NU, serie(D, [4.07, 8.33, 10.36, 16.7]), fiche={'iso': 4838534315, 'so': 3815933617}))
ok(r.get('revCagr') == 0.5293, 'NU : chiffre d\'affaires d\'une banque (obtenu %s)' % r.get('revCagr'))

# 9. Revenus operationnels trompeurs (Cintas, -23 %) : la marge brute passe avant
CT = dict(GOOGL, annualOperatingRevenue=serie(D, [v * 0.77 for v in (282.836e9, 307.394e9, 350.018e9, 402.836e9)]))
r, _ = lance(Faux(CT, PX_GOOGL, fiche=F_GOOGL))
ok(r.get('hist', {}).get('revenue') == [282.836e9, 307.394e9, 350.018e9, 402.836e9], 'CA : marge brute + cout des ventes prioritaire')

# 10. Nombre d'actions actuel indisponible (rate reseau) : le calage est IMPOSSIBLE, pas inutile. Pour TSM le BPA
#     serait 5 fois trop petit et le PER moyen (3,9) servirait de multiple de sortie au DCF : ni BPA ni PER.
r, _ = lance(Faux(TSM, serie(D, [74.5, 104.0, 197.5, 303.9]), ccy='TWD', panne=('quoteSummary',)))
h = r.get('hist', {})
ok('eps' not in h and 'pe' not in h and 'avgPe' not in r and 'sharesSrc' not in h, 'calage impossible : pas de BPA plutot qu\'un faux (obtenu %s)' % h.get('eps'))
ok('revenue' in h and r.get('sharesChange') == 0.0001, 'calage impossible : CA et variation des actions conserves')

# 10 a. PER MOYEN dans la devise du cours. ASML publie en euros et cote en dollars : sans conversion la moyenne
#     valait 46,37 alors que les quatre exercices affiches a cote donnent 42,02. C'est le multiple de sortie du DCF.
ASML = {'annualNetIncome': serie(D, [5.6242e9, 7.839e9, 7.5716e9, 9.6094e9]),
        'annualGrossProfit': serie(D, [10.7001e9, 14.1361e9, 14.492e9, 17.258e9]), 'annualCostOfRevenue': serie(D, [10.4733e9, 13.4224e9, 13.7709e9, 15.4093e9]),
        'annualOrdinarySharesNumber': serie(D, [394589411, 393421721, 393283720, 385417665])}
PX_ASML, F_ASML = serie(D, [660.84, 869.82, 739.31, 1423.0]), {'iso': 385417742, 'so': 385417742}
EURUSD = serie(D, [1.0851, 1.0843, 1.0397, 1.1855])
r, _ = lance(Faux(ASML, PX_ASML, ccy='EUR', fiche=F_ASML, taux=EURUSD))
ok(proche(r.get('avgPe'), 42.02, 0.002), 'ASML : PER moyen converti en dollars (obtenu %s)' % r.get('avgPe'))
ok(r.get('avgPeYears') == 4, 'ASML : PER moyen sur 4 exercices')
r, sortie = lance(Faux(ASML, PX_ASML, ccy='EUR', fiche=F_ASML, panne=('=X',)), 'ASML')
ok('avgPe' not in r and 'pe' not in r.get('hist', {}) and 'eps' in r.get('hist', {}), 'taux de change indisponible : pas de PER plutot qu\'un faux (obtenu %s)' % r.get('avgPe'))
ok('ASML' in sortie and 'EURUSD' in sortie, 'taux de change indisponible : ecrit au journal')
# Meme devise : rien ne change, et aucun taux n'est demande
y = Faux(GOOGL, PX_GOOGL, fiche=F_GOOGL)
r, _ = lance(y)
ok(r.get('avgPe') == 23.55 and not any('=X?' in u for u in y.appels), 'comptes en dollars : PER moyen inchange (obtenu %s)' % r.get('avgPe'))
# Londres : comptes en livres, cours en pence. La moyenne sortait 100 fois trop grande, donc etait ecartee.
LSEG = {'annualNetIncome': serie(D, [1.303e9, 761e6, 685e6, 1.249e9]),
        'annualGrossProfit': serie(D, [6.679e9, 7.236e9, 7.685e9, 8.233e9]), 'annualCostOfRevenue': serie(D, [1.064e9, 1.143e9, 1.173e9, 1.113e9]),
        'annualOrdinarySharesNumber': serie(D, [554446680, 540030026, 529846727, 509009651])}
r, _ = lance(Faux(LSEG, serie(D, [7406.0, 8942.0, 12035.0, 8122.0]), ccy='GBP', ccy_cours='GBp', fiche={'iso': 476424328, 'so': 476424328}))
ok(proche(r.get('avgPe'), 55.29, 0.002), 'LSEG : PER moyen en pence (obtenu %s)' % r.get('avgPe'))

# 10 bis. Fusion payee en actions apres la cloture (Waters, 59,5 -> 98,3 M), sans division : pas de calage.
#     BPA dilue publie : 10,76 $
WAT = {'annualNetIncome': serie(D, [707.8e6, 642.2e6, 637.8e6, 642.6e6]),
       'annualGrossProfit': serie(D, [1.72e9, 1.76e9, 1.76e9, 1.87e9]), 'annualCostOfRevenue': serie(D, [1.25e9, 1.20e9, 1.20e9, 1.29e9]),
       'annualOrdinarySharesNumber': serie(D, [59.104e6, 59.176e6, 59.388e6, 59.549e6])}
PX_WAT = serie(D, [328.6, 317.7, 415.5, 371.0])
r, _ = lance(Faux(WAT, PX_WAT, fiche={'iso': 98.286e6, 'so': 98.286e6, 'division': '2000-08-28'}))
ok(proche((r.get('hist', {}).get('eps') or [None])[-1], 10.79), 'fusion : BPA non divise (obtenu %s)' % r.get('hist', {}).get('eps'))

# 10 ter. Berkshire : comptes en actions A, cours de l'action B (1/1500), sans division
BRK = {'annualNetIncome': serie(D, [-22.8e9, 96.2e9, 89.0e9, 67.0e9]), 'annualOperatingRevenue': serie(D, [234e9, 439e9, 424e9, 410e9]),
       'annualOrdinarySharesNumber': serie(D, [1459733, 1441483, 1438223, 1438223])}
r, _ = lance(Faux(BRK, serie(D, [309.0, 357.0, 453.0, 500.0]), fiche={'iso': 2124519233, 'so': 1403805594, 'division': '2010-01-21'}))
ok(proche((r.get('hist', {}).get('eps') or [None])[-1], 31.5), 'Berkshire : BPA par action B (obtenu %s)' % r.get('hist', {}).get('eps'))

# 10 quater. Cout des ventes en retard d'un exercice (Arista) : revenus operationnels, puisqu'ils coincident ailleurs
ANET = dict(GOOGL, annualCostOfRevenue=serie(D[:3], [126.203e9, 133.332e9, 146.306e9]))
r, _ = lance(Faux(ANET, PX_GOOGL, fiche=F_GOOGL))
ok(r.get('hist', {}).get('revenue') == [282.836e9, 307.394e9, 350.018e9, 402.836e9] and r.get('revYears') == 4, 'exercice manquant complete (obtenu %s)' % r.get('hist', {}).get('revenue'))
r, _ = lance(Faux(dict(ANET, annualOperatingRevenue=CT['annualOperatingRevenue']), PX_GOOGL, fiche=F_GOOGL))
ok(r.get('hist', {}).get('revenue') == [282.836e9, 307.394e9, 350.018e9, None], 'exercice manquant NON complete quand les deux series divergent')

# 10 quinquies. Definition du nombre d'actions changee apres le premier exercice (Lilly) : faux rachats de 5,8 %.
#     Moyenne diluee publiee : -0,6 %
LLY = {'annualNetIncome': serie(D, [6.245e9, 5.240e9, 10.590e9, 20.640e9]),
       'annualGrossProfit': serie(D, [21.91e9, 27.04e9, 36.62e9, 54.0e9]), 'annualCostOfRevenue': serie(D, [6.63e9, 7.08e9, 8.42e9, 11.2e9]),
       'annualShareIssued': serie(D, [950.6e6, 949.8e6, 947.9e6, 944.8e6]),
       'annualOrdinarySharesNumber': serie(D, [950.2e6, 899.4e6, 897.5e6, 894.8e6])}
PX_LLY = serie(D, [344.0, 645.0, 811.0, 1030.0])
r, _ = lance(Faux(LLY, PX_LLY, fiche={'iso': 894e6, 'so': 894e6}))
ok(r.get('sharesChange') == -0.0051, 'Lilly : pas de faux rachats (obtenu %s)' % r.get('sharesChange'))
ok(proche((r.get('hist', {}).get('eps') or [None])[0], 6.90), 'Lilly : BPA 2022 proche des 6,90 publies')
NFLX = dict(LLY, annualShareIssued=serie(D, [4469.1e6, 4488.4e6, 4525.4e6, 4568.7e6]), annualOrdinarySharesNumber=serie(D, [4453.5e6, 4327.6e6, 4277.6e6, 4222.2e6]))
r, _ = lance(Faux(NFLX, PX_LLY, fiche={'iso': 4200e6, 'so': 4200e6}))
ok(r.get('sharesChange') == -0.0519, 'Netflix : vrais rachats conserves (obtenu %s)' % r.get('sharesChange'))

# 11. Yahoo ne repond pas du tout : la raison remonte au dashboard et au journal
r, sortie = lance(Faux(GOOGL, panne=('fundamentals-timeseries',)), 'GOOGL')
ok('hist' not in r and 'HTTP 500 simule' in (r.get('histErr') or ''), 'echec complet : raison transmise (obtenu %s)' % r.get('histErr'))
ok('GOOGL' in sortie, 'echec complet : titre cite dans le journal')
fuite = Yahoo._raison(Exception('404 for url: https://query2.finance.yahoo.com/x?crumb=SECRET'))
ok('SECRET' not in fuite and 'http' not in fuite, 'la raison ne contient ni adresse ni jeton (obtenu %s)' % fuite)
ok('yahoo' not in Yahoo._raison(Exception("HTTPSConnectionPool(host='query2.finance.yahoo.com', port=443): Read timed out.")), 'delai depasse : pas de texte technique')


class Casse(Faux):
    def _ca_secours(self, dated):
        raise NameError('panne interne')


r, sortie = lance(Casse(GOOGL, PX_GOOGL, fiche=F_GOOGL), 'GOOGL')
ok('roic' in r.get('hist', {}) and 'fcfCagr' in r, 'panne des series de secours : ROIC et FCF conserves')
ok('panne interne' in sortie, 'panne des series de secours : ecrite au journal')

# 12. Yahoo repond, mais sans aucun exercice (titre trop recent, ETF)
r, _ = lance(Faux({}))
ok('hist' not in r and r.get('histErr'), 'aucun exercice : raison transmise')

print('%d OK, %d echec(s)' % (p, f))
raise SystemExit(1 if f else 0)
