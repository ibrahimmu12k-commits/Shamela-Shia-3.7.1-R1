"""Consent is for an immutable selection, never for 'whatever is pending'."""
from collections import namedtuple
from qtpy import QtWidgets as W, QtCore as C

# Only audited (source, native volume id, material) grants belong here.
# A public catalogue and the legacy worker do not establish redistribution rights.
GRANTS = frozenset()
NAMES = {"abl": "مكتبة أهل البيت", "eshia": "مدرسة الفقاهة"}
Item = namedtuple("Item", "bid source title edition volumes text pdf_count size ids")
Selection = namedtuple("Selection", "items destination pdf bulk")


def catalog_revision(db):
    # Catch edits made by another window during confirmation, including WAL commits.
    result = []
    for name in ("bridge.db", "bridge.db-wal"):
        try:
            stat = (db / "abl" / name).stat()
            result.append((stat.st_ino, stat.st_size, stat.st_mtime_ns))
        except OSError:
            result.append(None)
    return tuple(result)


def selection(rows, root, pdf, bulk):
    items = {}
    for row in rows:
        text = not row["installed"]
        count = row["pdf_vols"] if pdf and not row["pdf_installed"] else 0
        if not text and not count:
            continue
        sizes = ([row["total_bytes"]] if text else []) + ([row["pdf_bytes"]] if count else [])
        item = Item(
            row["bid"],
            row["source"],
            row["title"],
            row["editor_edition"],
            row["volumes_count"],
            text,
            count,
            sum(sizes) if min(sizes) > 0 else None,
            row.get("volume_ids", ()),
        )
        items[item.bid] = item
    return Selection(tuple(items.values()), str(root.resolve()), pdf, bulk)


def allowed(plan):
    for item in plan.items:
        if len(item.ids) != item.volumes or item.source not in NAMES:
            return False
        for sid, has_pdf in item.ids:
            for kind, wanted in [("text", item.text), ("pdf", item.pdf_count and has_pdf)]:
                if wanted and (item.source, sid, kind) not in GRANTS:
                    return False
        if item.pdf_count and sum(int(yes) for _, yes in item.ids) != item.pdf_count:
            return False
    return bool(plan.items)


def confirm(parent, plan):
    items = plan.items
    size = (
        "غير معلوم"
        if any(x.size is None for x in items)
        else "{:,} بايت".format(sum(x.size for x in items))
    )
    box = W.QMessageBox(parent)
    box.setLayoutDirection(C.Qt.RightToLeft)
    box.setTextFormat(C.Qt.PlainText)
    box.setWindowTitle("تنزيل يدوي")
    box.setText(
        "تنزيل وتثبيت {} كتابًا من {}؟\nالنصوص: {} • ملفات PDF: {} • الحجم التقديري: {}\n"
        "الوجهة: {}\nتُحفظ النصوص والفهارس في database والمصوّرات في pdf.\n"
        "راجع المواد في التفاصيل قبل التأكيد.".format(
            len(items),
            " و".join(sorted({NAMES[x.source] for x in items})),
            sum(x.text for x in items),
            sum(x.pdf_count for x in items),
            size,
            plan.destination,
        )
    )
    box.setDetailedText(
        "\n".join(
            "{} · {} · {} · {} · {} مجلد · {} · PDF × {} · {}".format(
                x.bid,
                NAMES[x.source],
                x.title,
                x.edition,
                x.volumes,
                "نص" if x.text else "دون نص جديد",
                x.pdf_count,
                "، ".join(str(sid) for sid, _ in x.ids),
            )
            for x in items
        )
    )
    yes = box.addButton("تأكيد التنزيل", W.QMessageBox.AcceptRole)
    no = box.addButton("إلغاء", W.QMessageBox.RejectRole)
    box.setDefaultButton(no)
    box.setEscapeButton(no)
    box.exec_()
    return box.clickedButton() is yes
