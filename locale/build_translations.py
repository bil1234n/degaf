"""Build the translation files: Amharic (console and app), Afaan Oromo and Arabic (app).

Usage (from the backend folder):
    python locale/build_translations.py

Reads am_translations.py (the console's Amharic), api_translations.py and api_labels.py (what the server sends to the
app) and writes locale/<language>/LC_MESSAGES/django.po (readable) and django.mo (compiled, used by Django). Needs no
extra tools such as GNU gettext. Stops with an error when a translation lost or changed a placeholder such as
%(name)s or {wait}, so a broken text can't reach the app.
"""
import array
import re
import struct
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from am_translations import TR  # noqa: E402
from api_labels import AM_OVERRIDES, LABELS, PLANS, SERVICES  # noqa: E402
from api_translations import MESSAGES  # noqa: E402

LANGUAGES = {
    "am": ("Amharic", "nplurals=2; plural=(n > 1);"),
    "om": ("Afaan Oromo", "nplurals=2; plural=(n != 1);"),
    "ar": ("Arabic", "nplurals=6; plural=(n==0 ? 0 : n==1 ? 1 : n==2 ? 2 : n%100>=3 && n%100<=10 ? 3 : "
                     "n%100>=11 ? 4 : 5);"),
}
PLACEHOLDER = re.compile(r"%\(\w+\)s|\{\w*\}")


def header(lang, plural):
    return (
        "Project-Id-Version: Degaf 1.0\n"
        f"Language: {lang}\n"
        "MIME-Version: 1.0\n"
        "Content-Type: text/plain; charset=UTF-8\n"
        "Content-Transfer-Encoding: 8bit\n"
        f"Plural-Forms: {plural}\n"
    )


def app_texts():
    """msgid -> (am, om, ar) for everything the app is sent."""
    out = {}
    for table in (LABELS, PLANS, SERVICES, MESSAGES):
        for msgid, row in table.items():
            if msgid in out:
                raise SystemExit(f"Translated twice: {msgid!r}")
            out[msgid] = row
    return out


def catalogs():
    texts = app_texts()
    result = {"am": {k: v for k, v in TR.items() if v}, "om": {}, "ar": {}}
    for msgid, (am, om, ar) in texts.items():
        if am and (msgid not in result["am"] or msgid in AM_OVERRIDES):
            result["am"][msgid] = am
        if om:
            result["om"][msgid] = om
        if ar:
            result["ar"][msgid] = ar
    return texts, result


def check_placeholders(entries, lang):
    problems = []
    for msgid, msgstr in entries.items():
        if sorted(PLACEHOLDER.findall(msgid)) != sorted(PLACEHOLDER.findall(msgstr)):
            problems.append(f"  [{lang}] {msgid!r}\n        -> {msgstr!r}")
    return problems


def po_escape(text):
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def write_po(out, head, entries):
    lines = ['msgid ""', f'msgstr "{po_escape(head)}"', ""]
    for msgid, msgstr in entries.items():
        lines += [f'msgid "{po_escape(msgid)}"', f'msgstr "{po_escape(msgstr)}"', ""]
    path = out / "django.po"
    path.unlink(missing_ok=True)  # the old file may be read-only
    path.write_text("\n".join(lines), encoding="utf-8")


def write_mo(out, head, entries):
    """Compile a GNU .mo catalog (same algorithm as CPython's Tools/i18n/msgfmt.py)."""
    catalog = {"": head, **entries}
    keys = sorted(catalog)
    ids, strs, offsets = b"", b"", []
    for key in keys:
        k, v = key.encode("utf-8"), catalog[key].encode("utf-8")
        offsets.append((len(ids), len(k), len(strs), len(v)))
        ids += k + b"\0"
        strs += v + b"\0"
    keystart = 7 * 4 + 16 * len(keys)
    valuestart = keystart + len(ids)
    koffsets, voffsets = [], []
    for o1, l1, o2, l2 in offsets:
        koffsets += [l1, o1 + keystart]
        voffsets += [l2, o2 + valuestart]
    head_bytes = struct.pack("Iiiiiii", 0x950412DE, 0, len(keys), 7 * 4, 7 * 4 + len(keys) * 8, 0, 0)
    path = out / "django.mo"
    path.unlink(missing_ok=True)
    path.write_bytes(head_bytes + array.array("i", koffsets + voffsets).tobytes() + ids + strs)


def main():
    _, result = catalogs()
    problems = []
    for lang, entries in result.items():
        problems += check_placeholders(entries, lang)
    if problems:
        raise SystemExit("A translation lost or changed a placeholder:\n" + "\n".join(problems))
    for lang, entries in result.items():
        name, plural = LANGUAGES[lang]
        out = HERE / lang / "LC_MESSAGES"
        out.mkdir(parents=True, exist_ok=True)
        head = header(lang, plural)
        write_po(out, head, entries)
        write_mo(out, head, entries)
        print(f"Built {len(entries)} {name} translations in {out}")


if __name__ == "__main__":
    main()
