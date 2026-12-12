#!/usr/bin/env python3
"""Fetch the live menu (https://pomodori-menu.github.io/data/*.json) and emit src/menu_data.h.

Applies the same rules as the site's render():
  * "Spesiyal" = the imza category + every item (or variant) flagged sig in other categories
  * each category sorted by lowest price, ties keep menu order
  * empty categories hidden; drinks-* categories merged into one "drinks" category with sub-groups,
    inserted before "extras" (or at the end)
Fails loudly on a missing price, a variant without a price or an item missing from the Turkish menu.

Usage: gen_menu.py [--offline] [--bin menu.bin --txt menu.txt] [--no-header]
  offline: use tools/cache/*.json
  --bin/--txt: also write the lamp's runtime menu (binary, CRC-checked) and its version file; the lamps fetch these
               from the update site and swap menus without a firmware release (see menuLoad() in main.cpp)
"""
import json, os, struct, sys, unicodedata, urllib.request, zlib

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "cache")
OUT = os.path.join(HERE, "..", "src", "menu_data.h")
BASE = "https://pomodori-menu.github.io/data/"
LANGS = ["tr", "en"]


def get(name, offline):
    path = os.path.join(CACHE, name)
    if not offline:
        req = urllib.request.Request(BASE + name, headers={"User-Agent": "pomodori-lamp-build"})
        data = urllib.request.urlopen(req, timeout=15).read()
        os.makedirs(CACHE, exist_ok=True)
        open(path, "wb").write(data)
    return json.load(open(path, encoding="utf-8"))


def lowest(p):
    if p is None:
        return float("inf")
    if isinstance(p, dict):
        return min(p.values()) if p else float("inf")
    return p


def build(d, prices):
    pr = prices["prices"]
    base, rest = None, []
    for c in d["categories"]:
        (rest.append(c) if c["id"] != "imza" else None)
        if c["id"] == "imza":
            base = c
    sig_items = list(base["items"]) if base else []
    seen = {it["id"] for it in sig_items}
    for c in rest:
        for it in c["items"]:
            if it["id"] not in seen and (it.get("sig") or any(v.get("sig") for v in it.get("variants", []))):
                sig_items.append(dict(it, _from=c["id"]))
                seen.add(it["id"])
    cats = []
    if sig_items:
        cats.append({"id": "imza", "name": base["name"] if base else d["ui"]["sig"], "note": d["ui"].get("sigNote", ""),
                     "items": sig_items})
    cats += rest
    drinks = [c for c in cats if c["id"].startswith("drinks-") and c["items"]]
    cats = [c for c in cats if not c["id"].startswith("drinks-")]
    if drinks:
        gc = {"id": "drinks", "name": d["ui"].get("drinks") or drinks[0]["name"], "items": [], "groups": drinks}
        gi = next((i for i, c in enumerate(cats) if c["id"] == "extras"), len(cats))
        cats.insert(gi, gc)
    out = []
    for c in cats:
        groups = c.get("groups") or [None]
        items = []
        for g in groups:
            lst = g["items"] if g else c["items"]
            order = sorted(enumerate(lst), key=lambda t: (lowest(pr.get(t[1]["id"])), t[0]))
            for _, it in order:
                items.append((g["name"] if g else "", it))
        if not items:
            continue  # empty category is not shown
        out.append((c, items))
    return out


CAT_ICON = {"imza": 1, "soups": 2, "pasta": 3, "ravioli": 4, "bowls": 5, "salads": 6, "desserts": 7, "drinks": 8,
            "smoothies": 10, "extras": 9, "drinks-hot": 8, "drinks-cold": 10}


MINOR = {"e", "al", "alla", "di", "con", "del", "della", "da", "in"}


def disp(name):
    """'RICOTTA E SPINACI AL POMODORO' -> 'Ricotta e Spinaci al Pomodoro' (ASCII all-caps names only;
    Turkish names are already mixed case and Python's casing of I/İ is wrong for Turkish)."""
    if not name.isascii() or name.upper() != name:
        return name
    words = name.lower().split()
    return " ".join(w if (i and w in MINOR) else w[:1].upper() + w[1:] for i, w in enumerate(words))


# characters the lamp's fonts can draw (tools/gen_fonts.py); anything else is folded to its base letter or dropped
_BASE = {chr(c) for c in range(0x20, 0x7F)} | {chr(c) for c in range(0xA0, 0x100)} | set("ĞğİıŞş")
OK_NAME = _BASE                      # dish names use the serif face (no symbols)
OK_TEXT = _BASE | set("₺–—‘’“”…•→←×★")
WARN = []


def fold(s, ok):
    s = (s or "").replace("\n", " ")
    out = []
    for ch in s:
        if ch in ok:
            out.append(ch)
            continue
        base = "".join(c for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c))
        rep = {"’": "'", "‘": "'", "“": '"', "”": '"', "–": "-", "—": "-", "…": "..."}.get(ch, base)
        rep = "".join(c for c in rep if c in ok)
        WARN.append(f"{ch!r} -> {rep!r}")
        out.append(rep)
    return "".join(out)


def bstr(s, ok=OK_TEXT):
    b = fold(s, ok).encode("utf-8") + b"\0"
    if len(b) > 1000:
        sys.exit(f"string too long for the lamp: {s[:40]}...")
    return struct.pack("<H", len(b)) + b


def cstr(s):
    return '"' + (s or "").replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") + '"'


def arg(name):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else None


def main():
    offline = "--offline" in sys.argv
    bin_out, txt_out = arg("--bin"), arg("--txt")
    import time
    built = int(time.time())
    blob = bytearray(b"PMN1") + struct.pack("<I", built)   # build time: the lamp keeps whichever menu is newer
    ver = get("version.json", offline)["v"]
    prices = get("prices.json", offline)
    data = {L: get(f"menu-{L}.json", offline) for L in LANGS}
    tr_items = {}
    for c in data["tr"]["categories"]:
        for it in c["items"]:
            tr_items[it["id"]] = (c["id"], it)
    lines = ["// generated by tools/gen_menu.py from " + BASE + " - do not edit",
             f"// menu version {ver}", "#pragma once", '#include "menu_types.h"', "",
             f'#define MENU_VERSION "{ver}"', f"#define MENU_BUILT {built}UL", f"#define MENU_CURRENCY {cstr(prices['currency'])}", ""]
    pr = prices["prices"]
    summary = []
    blob += bstr(ver) + struct.pack("<B", len(LANGS))
    for L in LANGS:
        d = data[L]
        cats = build(d, prices)
        ui = d["ui"]
        blob += bstr(L) + bstr(ui.get("note")) + bstr(ui.get("tagline")) + bstr(ui.get("currencyNote")) + struct.pack("<B", len(cats))
        cat_syms = []
        for ci, (c, items) in enumerate(cats):
            item_syms = []
            blob += bstr(c["id"]) + bstr(c["name"]) + bstr(c.get("note")) + struct.pack("<BB", CAT_ICON.get(c["id"], 3), len(items))
            for ii, (group, it) in enumerate(items):
                p = pr.get(it["id"])
                vsym = "nullptr"
                nv = 0
                if isinstance(p, dict) and it.get("variants"):
                    missing = [v["k"] for v in it["variants"] if v["k"] not in p]
                    if missing:
                        sys.exit(f"{L}: {it['id']} has variants without a price: {missing}")
                    vs = it["variants"]
                    vsym = f"V_{L}_{ci}_{ii}"
                    lines.append(f"static const MVariant {vsym}[] = {{" + ", ".join(
                        f"{{{cstr(v['name'])}, {p[v['k']]}, {1 if v.get('sig') else 0}}}" for v in vs) + "};")
                    nv = len(vs)
                    price = min(p[v["k"]] for v in vs)
                    pmax = max(p[v["k"]] for v in vs)
                elif isinstance(p, int) and p > 0:
                    price = pmax = p
                else:
                    sys.exit(f"{L}: {it['id']} ({it['name']}) has no usable price: {p!r}")
                if it["id"] not in tr_items:
                    sys.exit(f"{L}: {it['id']} missing from the Turkish menu")
                sig = 1 if (it.get("sig") or c["id"] == "imza" or any(v.get("sig") for v in it.get("variants", []))) else 0
                blob += (bstr(it["id"]) + bstr(disp(it["name"]), OK_NAME) + bstr(it.get("desc")) + bstr(group) +
                         struct.pack("<HHBB", price, pmax, sig, nv))
                if nv:
                    for v in it["variants"]:
                        blob += bstr(v["name"]) + struct.pack("<HB", p[v["k"]], 1 if v.get("sig") else 0)
                item_syms.append(f"  {{{cstr(it['id'])}, {cstr(disp(it['name']))}, {cstr(it.get('desc'))}, {cstr(group)}, "
                                 f"{price}, {pmax}, {nv}, {vsym}, {sig}}},")
            isym = f"I_{L}_{ci}"
            lines.append(f"static const MItem {isym}[] = {{")
            lines += item_syms
            lines.append("};")
            cat_syms.append(f"  {{{cstr(c['id'])}, {cstr(c['name'])}, {cstr(c.get('note'))}, {len(items)}, {isym}, "
                            f"{CAT_ICON.get(c['id'], 3)}}},")
            if L == "tr":
                summary.append(f"{c['name']}({len(items)})")
        if len(cats) > 8:
            sys.exit(f"{L}: {len(cats)} non-empty categories, the lamp's category grid shows 8 - page drawCats() first")
        lines.append(f"static const MCat C_{L}[] = {{")
        lines += cat_syms
        lines.append("};")
        ui = d["ui"]
        lines.append(f"static const MLang L_{L} = {{{cstr(L)}, {len(cats)}, C_{L}, {cstr(ui.get('note'))}, "
                     f"{cstr(ui.get('tagline'))}, {cstr(ui.get('currencyNote'))}}};")
        lines.append("")
    lines.append("static const MLang* const MENU_LANGS[] = {" + ", ".join(f"&L_{L}" for L in LANGS) + "};")
    lines.append(f"static const int MENU_NLANGS = {len(LANGS)};")
    if "--no-header" not in sys.argv:
        open(OUT, "w", encoding="utf-8").write("\n".join(lines) + "\n")
    if bin_out:
        blob += struct.pack("<I", zlib.crc32(bytes(blob)) & 0xFFFFFFFF)
        open(bin_out, "wb").write(bytes(blob))
    if txt_out:
        open(txt_out, "w").write(ver + "\n")
    for w in sorted(set(WARN)):
        print("glyph folded:", w)
    print("menu", ver, " ".join(summary), f"bin {len(blob)} B" if bin_out else "")


if __name__ == "__main__":
    main()
