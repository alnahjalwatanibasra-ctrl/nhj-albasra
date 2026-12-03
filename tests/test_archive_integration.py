from unittest.mock import Mock

import pytest
from openpyxl import Workbook, load_workbook
from PIL import Image
from PySide6.QtCore import Qt

from arjif_archive.core import excel, extraction, fixed_fields, pipeline, provider_http, storage
from arjif_archive.core.provider_selection import read_connection
from arjif_archive.ui.announcement_preview import AnnouncementPreview
from ui.app import create_app


def test_reexport_prunes_excluded_owned_image_and_preserves_other_files(tmp_path, monkeypatch):
    db_path = tmp_path / "archive.db"
    archive_root = tmp_path / "exports"
    source = tmp_path / "source"
    source.mkdir()
    monkeypatch.setattr(pipeline, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(pipeline, "DEFAULT_ARCHIVE", tmp_path / "default")
    names = ("حيدر علي", "محمد حسن", "سالم زيد", "طارق وليد")
    for index, color in enumerate(("red", "blue", "white", "green"), 1):
        Image.new("RGB", (32, 48), color).save(source / f"{index}.png")
    batch = storage.create_batch(str(source), db_path=db_path)
    other_batch = storage.create_batch(str(source), db_path=db_path)
    with storage.connect(db_path) as db:
        db.executemany(
            """INSERT INTO requests (id,batch_id,page_no,person_name,ministry,target_type,name_status)
               VALUES (?,?,?,?,?,'individual','manual')""",
            [(f"r{index}", batch, index, name, "وزارة الصحة") for index, name in enumerate(names, 1)],
        )

    package_name = "تجربة حفظ"
    pipeline.save_named_images(batch, archive_root, db_path, package_name)
    workbook_path = excel.export_batch(batch, package_name, archive_root, db_path)
    images = workbook_path.parent / "الصور"
    excluded, replaced, other, kept = (images / f"{name}.png" for name in names)
    unrelated = images / "صورة يدوية.png"
    unrelated.write_bytes(b"unrelated")
    replaced.write_bytes(b"replaced")
    with storage.connect(db_path) as db:
        db.execute("INSERT INTO requests (id,batch_id,page_no,image_path) VALUES ('other',?,1,?)",
                   (other_batch, str(other)))
    source.rename(tmp_path / "source-moved")
    for index in (1, 2, 3):
        storage.set_request_exclusion(batch, f"r{index}", True, db_path)

    pipeline.save_named_images(batch, archive_root, db_path, package_name)
    excel.export_batch(batch, package_name, archive_root, db_path)
    assert pipeline.prune_excluded_images(batch, archive_root, db_path, package_name) == 1
    assert not excluded.exists()
    assert replaced.read_bytes() == b"replaced"
    assert unrelated.read_bytes() == b"unrelated"
    assert other.is_file() and kept.is_file()
    workbook = load_workbook(workbook_path, read_only=True)
    try:
        assert [name_cell.value for _, name_cell, *_ in list(workbook["الطلبات"].rows)[1:]] == [names[-1]]
    finally:
        workbook.close()

    assert pipeline.batch_cache_file(batch, 1, archive_root).is_file()
    storage.set_request_exclusion(batch, "r1", False, db_path)
    pipeline.save_named_images(batch, archive_root, db_path, package_name)
    assert excluded.is_file()


def test_publication_can_export_valid_rows_and_review_incomplete_rows(tmp_path):
    app = create_app([])
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "الطلبات"
    for row in (
        ("تسلسل", "مَن يخصّه الطلب", "الموضوع", "الجهة المختصة", "نوع المستهدف"),
        (11, "ابراهيم سالم", "طلب", "وزارة الصحة", "شخص"),
        (12, "", "طلب", "وزارة الصحة", "طلب عام"),
        (13, "علي زيد", "طلب", "", "شخص"),
        (14, "", "طلب", "وزارة النفط", "شخص"),
        (15, "حيدر حسن", "طلب", "وزارة الصحة", "شخص"),
    ):
        sheet.append(row)
    workbook_path = tmp_path / "طلبات.xlsx"
    workbook.save(workbook_path)
    workbook.close()
    preview = AnnouncementPreview(fixed_fields.load_template())
    try:
        preview.open_workbook(workbook_path)
        assert preview.skipped_general == 1
        assert len(preview.entries) == 4
        assert preview.export_button.isEnabled()
        assert preview.table.item(1, 0).checkState() == Qt.CheckState.Unchecked
        assert preview.table.item(2, 0).checkState() == Qt.CheckState.Unchecked
        preview.table.item(1, 3).setText("وزارة النفط")
        preview.table.item(1, 0).setCheckState(Qt.CheckState.Checked)
        preview.refresh()
        assert [item.source_row for page in preview.pages for item in page.entries] == [2, 6, 4]
        assert preview.export_button.isEnabled()
        assert len(fixed_fields.export_pages(preview.layout_definition, preview.pages,
                                             "3/12/2026", tmp_path / "pngs")) == 1
    finally:
        preview.close()
        app.processEvents()


def test_gemini_uses_configured_order_for_missing_model_and_keeps_503_recovery(tmp_path, monkeypatch):
    key_file = tmp_path / "key.txt"
    key_file.write_text("AIza" + "A" * 35, encoding="ascii")
    image = tmp_path / "page.png"
    Image.new("RGB", (32, 48), "white").save(image)
    choices = (" models/gemini-first ", "invalid", "gemini-second", "models/gemini-second")
    connection = read_connection(str(key_file), google_models=choices)

    send = Mock(side_effect=[provider_http.ProviderModelUnavailableError("HTTP 404"), {}, {}])
    monkeypatch.setattr(extraction.gemini, "read_pages", send)
    monkeypatch.setattr(extraction, "_parse_pages", lambda response, pages: {})
    extraction.extract_pages([(1, str(image))], connection)
    extraction.extract_pages([(2, str(image))], connection)
    assert [call.args[0] for call in send.call_args_list] == ["gemini-first", "gemini-second", "gemini-second"]

    connection = read_connection(str(key_file), google_models=choices)
    send.reset_mock(side_effect=True)
    send.side_effect = provider_http.ProviderUnavailableError("HTTP 503")
    with pytest.raises(provider_http.ProviderUnavailableError):
        extraction.extract_pages([(1, str(image))], connection)
    assert connection.model == "gemini-first"
    send.assert_called_once()

    key_file.write_text("sk-ant-api03-" + "A" * 35, encoding="ascii")
    connection = read_connection(str(key_file), google_models=choices)
    assert connection.model == extraction.alternate_providers.ALTERNATE_MODELS["anthropic"]
