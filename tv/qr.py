"""Kleiner QR-Code-Kodierer (nur Standardbibliothek) für den Kopplungscode der Fernbedienung und den
Freundschafts-Mix.

Byte-Modus, Fehlerkorrektur L, Versionen 1–20 (bis 858 Zeichen). Ausgabe als Matrix oder als SVG.
"""

from __future__ import annotations

# Stufe L je Version: (Korrekturbytes je Block, [(Blöcke, Datenbytes je Block), …], Lagen der Ausrichtungsmuster)
_VERSIONEN = {
    1: (7, [(1, 19)], []), 2: (10, [(1, 34)], [6, 18]), 3: (15, [(1, 55)], [6, 22]),
    4: (20, [(1, 80)], [6, 26]), 5: (26, [(1, 108)], [6, 30]), 6: (18, [(2, 68)], [6, 34]),
    7: (20, [(2, 78)], [6, 22, 38]), 8: (24, [(2, 97)], [6, 24, 42]), 9: (30, [(2, 116)], [6, 26, 46]),
    10: (18, [(2, 68), (2, 69)], [6, 28, 50]), 11: (20, [(4, 81)], [6, 30, 54]),
    12: (24, [(2, 92), (2, 93)], [6, 32, 58]), 13: (26, [(4, 107)], [6, 34, 62]),
    14: (30, [(3, 115), (1, 116)], [6, 26, 46, 66]), 15: (22, [(5, 87), (1, 88)], [6, 26, 48, 70]),
    16: (24, [(5, 98), (1, 99)], [6, 26, 50, 74]), 17: (28, [(1, 107), (5, 108)], [6, 30, 54, 78]),
    18: (30, [(5, 120), (1, 121)], [6, 30, 56, 82]), 19: (28, [(3, 113), (4, 114)], [6, 30, 58, 86]),
    20: (28, [(3, 107), (5, 108)], [6, 34, 62, 90]),
}


def _datenbytes(version: int) -> int:
    return sum(b * k for b, k in _VERSIONEN[version][1])


def _laengenbits(version: int) -> int:
    return 8 if version <= 9 else 16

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


def _bits(daten: bytes, kapazitaet: int, laengenbits: int = 8) -> list[int]:
    b: list[int] = []

    def put(wert: int, laenge: int) -> None:
        b.extend((wert >> (laenge - 1 - i)) & 1 for i in range(laenge))

    put(0b0100, 4)
    put(len(daten), laengenbits)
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
    lagen = _VERSIONEN[version][2]
    for mr in lagen:                                            # Ausrichtungsmuster (nicht auf den Suchmustern)
        for mc in lagen:
            if (mr, mc) in ((6, 6), (6, lagen[-1]), (lagen[-1], 6)):
                continue
            for r in range(-2, 3):
                for c in range(-2, 3):
                    setze(mr + r, mc + c, 1 if max(abs(r), abs(c)) != 1 else 0)
    if version >= 7:                                            # Versionsinformation (2 × 18 Bit)
        rest = version << 12
        for i in range(17, 11, -1):
            if rest & (1 << i):
                rest ^= 0x1F25 << (i - 12)
        vbits = (version << 12) | rest
        for i in range(18):
            bit = (vbits >> i) & 1
            a, b = n - 11 + i % 3, i // 3
            setze(a, b, bit)
            setze(b, a, bit)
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
    version = next((v for v in _VERSIONEN
                    if 4 + _laengenbits(v) + 8 * len(daten) <= 8 * _datenbytes(v)), None)
    if version is None:
        raise ValueError("Text zu lang für den QR-Code")
    ec, gruppen, _ = _VERSIONEN[version]
    worte_alle = _bits(daten, _datenbytes(version), _laengenbits(version))
    bloecke, pos = [], 0                        # in Blöcke teilen, je Block Korrektur, dann verschränken
    for anzahl, k in gruppen:
        for _ in range(anzahl):
            bloecke.append(worte_alle[pos:pos + k])
            pos += k
    korrektur = [_rs(b, ec) for b in bloecke]
    worte = [b[i] for i in range(max(map(len, bloecke))) for b in bloecke if i < len(b)]
    worte += [k[i] for i in range(ec) for k in korrektur]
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


# --------------------------------------------------------------------------- Lesen (Freundes-Mix vom Handy)
# Das Handy findet den Code im Foto und tastet das Raster ab; hier wird das Raster entschlüsselt
# (Formatinformation, Maske, Blöcke, Reed-Solomon-Korrektur). Nur Stufe L und Byte-Modus – so wie wir schreiben.

def _gdiv(a: int, b: int) -> int:
    if b == 0:
        raise ZeroDivisionError
    return 0 if a == 0 else _EXP[(_LOG[a] - _LOG[b]) % 255]


def _poly_wert(p: list[int], x: int) -> int:
    """p niedrigste Potenz zuerst."""
    y = 0
    for c in reversed(p):
        y = _gmul(y, x) ^ c
    return y


def _rs_korrigieren(block: list[int], ec: int) -> list[int]:
    """Reed-Solomon (Berlekamp-Massey, Chien, Forney) – korrigiert bis zu ec//2 Fehler; ValueError sonst."""
    n = len(block)
    s = [0] * ec
    for i in range(ec):
        x = _EXP[i]
        y = 0
        for c in block:
            y = _gmul(y, x) ^ c
        s[i] = y
    if not any(s):
        return block
    c_, b_, l_, m_, bb = [1], [1], 0, 1, 1
    for k in range(ec):
        d = s[k]
        for i in range(1, l_ + 1):
            if i < len(c_):
                d ^= _gmul(c_[i], s[k - i])
        if d == 0:
            m_ += 1
            continue
        coef = _gdiv(d, bb)
        neu = c_ + [0] * max(0, len(b_) + m_ - len(c_))
        for i, v in enumerate(b_):
            neu[i + m_] ^= _gmul(coef, v)
        if 2 * l_ <= k:
            b_, l_, bb, m_ = c_, k + 1 - l_, d, 1
        else:
            m_ += 1
        c_ = neu
    stellen = [k for k in range(n) if _poly_wert(c_, _EXP[(255 - (n - 1 - k)) % 255]) == 0]
    if len(stellen) != l_ or l_ > ec // 2:
        raise ValueError("zu viele Lesefehler")
    omega = [0] * ec
    for i, si in enumerate(s):
        for j, cj in enumerate(c_):
            if i + j < ec:
                omega[i + j] ^= _gmul(si, cj)
    ableitung = [c_[i] if i % 2 == 1 else 0 for i in range(1, len(c_))]
    out = list(block)
    for k in stellen:
        x = _EXP[(n - 1 - k) % 255]
        xinv = _EXP[(255 - (n - 1 - k)) % 255]
        nenner = _poly_wert(ableitung, xinv)
        if nenner == 0:
            raise ValueError("zu viele Lesefehler")
        out[k] ^= _gmul(x, _gdiv(_poly_wert(omega, xinv), nenner))
    if any(_poly_wert(list(reversed(out)), _EXP[i]) for i in range(ec)):
        raise ValueError("zu viele Lesefehler")
    return out


def _format_lesen(m) -> int | None:
    """Maske aus der Formatinformation (beide Kopien, bis zu 3 Bitfehler) – nur Stufe L."""
    n = len(m)
    a = [m[i][8] for i in range(6)] + [m[7][8], m[8][8], m[8][7]] + [m[8][14 - i] for i in range(9, 15)]
    b = [m[8][n - 1 - i] for i in range(8)] + [m[n - 15 + i][8] for i in range(8, 15)]
    beste = None
    for maske in range(8):
        f = _format_bits(maske)
        soll = [(f >> i) & 1 for i in range(15)]
        d = min(sum(x != y for x, y in zip(a, soll)), sum(x != y for x, y in zip(b, soll)))
        if beste is None or d < beste[0]:
            beste = (d, maske)
    return beste[1] if beste and beste[0] <= 3 else None


def matrix_lesen(m: list[list[int]]) -> str:
    """Text aus einem abgetasteten Raster (1 = dunkel). ValueError, wenn es kein lesbarer Code ist."""
    n = len(m)
    version = (n - 17) // 4
    if n < 21 or (n - 17) % 4 or version not in _VERSIONEN or any(len(z) != n for z in m):
        raise ValueError("kein lesbarer QR-Code")
    maske = _format_lesen(m)
    if maske is None:
        raise ValueError("kein lesbarer QR-Code (oder nicht von „Mein Fernsehen“)")
    _, fest = _grundmuster(version)
    plaetze, c, hoch = [], n - 1, True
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
    f = _MASKEN[maske]
    bits = [m[r][cc] ^ (1 if f(r, cc) else 0) for r, cc in plaetze]
    ec, gruppen, _ = _VERSIONEN[version]
    laengen = [k for anzahl, k in gruppen for _ in range(anzahl)]
    gesamt = sum(laengen) + ec * len(laengen)
    worte = [int("".join(map(str, bits[i * 8:i * 8 + 8])), 2) for i in range(gesamt)]
    bloecke = [[] for _ in laengen]
    pos = 0
    for i in range(max(laengen)):
        for b, k in enumerate(laengen):
            if i < k:
                bloecke[b].append(worte[pos])
                pos += 1
    for i in range(ec):
        for b in range(len(laengen)):
            bloecke[b].append(worte[pos])
            pos += 1
    daten = []
    for b, k in zip(bloecke, laengen):
        daten += _rs_korrigieren(b, ec)[:k]
    strom = "".join(format(w, "08b") for w in daten)
    if strom[:4] != "0100":
        raise ValueError("kein Freundes-Mix")
    lb = _laengenbits(version)
    anzahl = int(strom[4:4 + lb], 2)
    roh = strom[4 + lb:4 + lb + 8 * anzahl]
    if len(roh) < 8 * anzahl:
        raise ValueError("kein lesbarer QR-Code")
    try:
        return bytes(int(roh[i:i + 8], 2) for i in range(0, len(roh), 8)).decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("kein Freundes-Mix") from None


def raster_lesen(raster: list[str]) -> str:
    """Text aus Rastern der Fernbedienung ("<Größe>:<Hex der Bits zeilenweise>").
    Probiert jedes (auch gespiegelt, falls eine Selfie-Kamera spiegelt); ValueError, wenn keins lesbar ist."""
    for eintrag in list(raster)[:16]:
        if not isinstance(eintrag, str) or ":" not in eintrag:
            continue
        groesse, _, hexteil = eintrag.partition(":")
        if not groesse.isdigit():
            continue
        n = int(groesse)
        if not (21 <= n <= 97 and (n - 17) % 4 == 0) or len(hexteil) != (n * n + 3) // 4:
            continue
        try:
            bits = bin(int(hexteil, 16))[2:].zfill(len(hexteil) * 4)
        except ValueError:
            continue
        m = [[int(bits[r * n + c]) for c in range(n)] for r in range(n)]
        for kandidat in (m, [list(z) for z in zip(*m)]):
            try:
                return matrix_lesen(kandidat)
            except (ValueError, IndexError):
                pass
    raise ValueError("kein lesbarer QR-Code")
