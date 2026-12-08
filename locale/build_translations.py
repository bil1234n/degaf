"""Build the Amharic translation files from locale/am_translations.py.

Usage (from the backend folder):
    python locale/build_translations.py

Writes locale/am/LC_MESSAGES/django.po (readable) and django.mo (compiled, used by
Django). Needs no extra tools such as GNU gettext.
"""
import array
import struct
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from am_translations import TR  # noqa: E402

OUT = HERE / "am" / "LC_MESSAGES"
HEADER = (
    "Project-Id-Version: Degaf 1.0\n"
    "Language: am\n"
    "MIME-Version: 1.0\n"
    "Content-Type: text/plain; charset=UTF-8\n"
    "Content-Transfer-Encoding: 8bit\n"
    "Plural-Forms: nplurals=2; plural=(n > 1);\n"
)


def po_escape(text):
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def write_po(entries):
    lines = ['msgid ""', f'msgstr "{po_escape(HEADER)}"', ""]
    for msgid, msgstr in entries.items():
        lines += [f'msgid "{po_escape(msgid)}"', f'msgstr "{po_escape(msgstr)}"', ""]
    (OUT / "django.po").write_text("\n".join(lines), encoding="utf-8")


def write_mo(entries):
    """Compile a GNU .mo catalog (same algorithm as CPython's Tools/i18n/msgfmt.py)."""
    catalog = {"": HEADER, **entries}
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
    header = struct.pack("Iiiiiii", 0x950412DE, 0, len(keys), 7 * 4, 7 * 4 + len(keys) * 8, 0, 0)
    (OUT / "django.mo").write_bytes(header + array.array("i", koffsets + voffsets).tobytes() + ids + strs)


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    entries = {k: v for k, v in TR.items() if v}
    write_po(entries)
    write_mo(entries)
    print(f"Built {len(entries)} Amharic translations in {OUT}")
