"""Kleiner QR-Code-Kodierer (nur Standardbibliothek) für den Kopplungscode der Fernbedienung.

Byte-Modus, Fehlerkorrektur L, Versionen 1–5 (bis 106 Zeichen) – genug für eine Adresse wie
http://192.168.0.10:8770/fb/?k=1234. Ausgabe als Matrix oder als SVG.
"""

from __future__ import annotations

# Version: (Datenbytes, Korrekturbytes, Mittelpunkt des Ausrichtungsmusters oder None) – alle mit einem Block (Stufe L)
_VERSIONEN = {1: (19, 7, None), 2: (34, 10, 18), 3: (55, 15, 22), 4: (80, 20, 26), 5: (108, 26, 30)}

_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _gmul(a: int, b: int) -> int:
    return 0 if a == 0 or b == 0 else _EXP[_LOG[a] + _LOG[b]]


def _rs(daten: list[int], n: int) -> list[int]:
    gen = [1]
    for i in range(n):
        gen = [a ^ _gmul(b, _EXP[i]) for a, b in zip(gen + [0], [0] + gen)]
    rest = list(daten) + [0] * n
    for i in range(len(daten)):
        f = rest[i]
        if f:
            for j, g in enumerate(gen):
                rest[i + j] ^= _gmul(g, f)
    return rest[len(daten):]


def _bits(daten: bytes, kapazitaet: int) -> list[int]:
    b: list[int] = []

    def put(wert: int, laenge: int) -> None:
        b.extend((wert >> (laenge - 1 - i)) & 1 for i in range(laenge))

    put(0b0100, 4)
    put(len(daten), 8)
    for c in daten:
        put(c, 8)
    put(0, min(4, kapazitaet * 8 - len(b)))
    while len(b) % 8:
        b.append(0)
    worte = [int("".join(map(str, b[i:i + 8])), 2) for i in range(0, len(b), 8)]
    füll = [0xEC, 0x11]
    while len(worte) < kapazitaet:
        worte.append(füll[(len(worte) - len(b) // 8) % 2])
    return worte


def _format_bits(maske: int) -> int:
    daten = (0b01 << 3) | maske            # Stufe L = 01
    rest = daten << 10
    for i in range(14, 9, -1):
        if rest & (1 << i):
            rest ^= 0x537 << (i - 10)
    return ((daten << 10) | rest) ^ 0x5412


_MASKEN = [
    lambda r, c: (r + c) % 2 == 0,
    lambda r, c: r % 2 == 0,
    lambda r, c: c % 3 == 0,
    lambda r, c: (r + c) % 3 == 0,
    lambda r, c: (r // 2 + c // 3) % 2 == 0,
    lambda r, c: (r * c) % 2 + (r * c) % 3 == 0,
    lambda r, c: ((r * c) % 2 + (r * c) % 3) % 2 == 0,
    lambda r, c: ((r + c) % 2 + (r * c) % 3) % 2 == 0,
]


def _grundmuster(version: int):
    n = 17 + 4 * version
    m = [[0] * n for _ in range(n)]
    fest = [[False] * n for _ in range(n)]

    def setze(r, c, v):
        m[r][c] = v
        fest[r][c] = True

    for (r0, c0) in ((0, 0), (0, n - 7), (n - 7, 0)):          # Suchmuster mit hellem Rand
        for r in range(-1, 8):
            for c in range(-1, 8):
                rr, cc = r0 + r, c0 + c
                if 0 <= rr < n and 0 <= cc < n:
                    innen = 0 <= r <= 6 and 0 <= c <= 6 and (r in (0, 6) or c in (0, 6) or (2 <= r <= 4 and 2 <= c <= 4))
                    setze(rr, cc, 1 if innen else 0)
    for i in range(8, n - 8):                                   # Taktlinien
        setze(6, i, 1 - i % 2)
        setze(i, 6, 1 - i % 2)
    mitte = _VERSIONEN[version][2]
    if mitte:                                                   # Ausrichtungsmuster
        for r in range(-2, 3):
            for c in range(-2, 3):
                setze(mitte + r, mitte + c, 1 if max(abs(r), abs(c)) != 1 else 0)
    setze(n - 8, 8, 1)                                          # dunkles Modul
    for i in range(9):                                          # Platz für Formatinformation freihalten
        if not fest[8][i]:
            fest[8][i] = True
        if not fest[i][8]:
            fest[i][8] = True
    for i in range(8):
        fest[8][n - 1 - i] = True
        fest[n - 1 - i][8] = True
    return m, fest


def _format_setzen(m, maske: int) -> None:
    n = len(m)
    f = _format_bits(maske)
    bit = [(f >> i) & 1 for i in range(15)]
    for i in range(6):                     # m[zeile][spalte]
        m[i][8] = bit[i]
    m[7][8] = bit[6]
    m[8][8] = bit[7]
    m[8][7] = bit[8]
    for i in range(9, 15):
        m[8][14 - i] = bit[i]
    for i in range(8):
        m[8][n - 1 - i] = bit[i]
    for i in range(8, 15):
        m[n - 15 + i][8] = bit[i]
    m[n - 8][8] = 1


def _strafe(m) -> int:
    n = len(m)
    s = 0
    for zeilen in (m, [list(x) for x in zip(*m)]):
        for z in zeilen:
            lauf, vorher = 1, z[0]
            for v in z[1:]:
                if v == vorher:
                    lauf += 1
                else:
                    if lauf >= 5:
                        s += lauf - 2
                    lauf, vorher = 1, v
            if lauf >= 5:
                s += lauf - 2
            t = "".join(map(str, z))
            s += 40 * (t.count("10111010000") + t.count("00001011101"))
    for r in range(n - 1):
        for c in range(n - 1):
            if m[r][c] == m[r][c + 1] == m[r + 1][c] == m[r + 1][c + 1]:
                s += 3
    dunkel = sum(map(sum, m)) * 100 // (n * n)
    s += abs(dunkel - 50) // 5 * 10
    return s


def matrix(text: str) -> list[list[int]]:
    daten = text.encode("utf-8")
    version = next((v for v, (k, _, _) in _VERSIONEN.items() if len(daten) + 2 <= k), None)
    if version is None:
        raise ValueError("Text zu lang für den QR-Code")
    k, ec, _ = _VERSIONEN[version]
    worte = _bits(daten, k)
    worte += _rs(worte, ec)
    bits = [(w >> (7 - i)) & 1 for w in worte for i in range(8)]
    grund, fest = _grundmuster(version)
    n = len(grund)
    plaetze = []
    c = n - 1
    hoch = True
    while c > 0:
        if c == 6:
            c -= 1
        for i in range(n):
            r = n - 1 - i if hoch else i
            for cc in (c, c - 1):
                if not fest[r][cc]:
                    plaetze.append((r, cc))
        hoch = not hoch
        c -= 2
    beste = None
    for maske, f in enumerate(_MASKEN):
        m = [z[:] for z in grund]
        for (r, cc), b in zip(plaetze, bits + [0] * (len(plaetze) - len(bits))):
            m[r][cc] = b ^ (1 if f(r, cc) else 0)
        _format_setzen(m, maske)
        p = _strafe(m)
        if beste is None or p < beste[0]:
            beste = (p, m)
    return beste[1]


def svg(text: str, rand: int = 4) -> str:
    m = matrix(text)
    n = len(m) + 2 * rand
    pfad = "".join(f"M{c + rand},{r + rand}h1v1h-1z" for r, z in enumerate(m) for c, v in enumerate(z) if v)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {n} {n}" shape-rendering="crispEdges">'
            f'<rect width="{n}" height="{n}" fill="#fff"/><path d="{pfad}" fill="#000"/></svg>')
