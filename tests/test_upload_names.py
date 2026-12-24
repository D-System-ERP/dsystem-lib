import unicodedata
from io import BytesIO
from urllib.parse import quote

import pytest
from fastapi import UploadFile
from starlette.datastructures import Headers

from dsystem.dependencies import upload as upload_module
from dsystem.dependencies.upload import shown_name, upload_to_storage

PDF = b"%PDF-1.7\n" + b"0" * 16


@pytest.mark.parametrize(
    ("given", "shown"),
    [
        ("Чертёж стола.pdf", "Чертёж стола.pdf"),
        ("Oʻlchamlar (2).pdf", "Oʻlchamlar (2).pdf"),
        ("scan.png", "scan.png"),
        ("C:\\Users\\Anvar\\Смета.xlsx", "Смета.xlsx"),
        ("../../etc/passwd", "passwd"),
        ("акт\r\nSet-Cookie: x\x00.pdf", "актSet-Cookie: x.pdf"),
        ("счёт\u202efdp.exe", "счётfdp.exe"),
        ("  акт.pdf ", "акт.pdf"),
        ("Договор\u00a0№ 5\u202fPM.pdf", "Договор № 5 PM.pdf"),
        ("%D0%A7%D0%B5%D1%80%D1%82%D1%91%D0%B6%20%E2%84%96%201.pdf", "Чертёж № 1.pdf"),
        ("a%22b.pdf", 'a"b.pdf'),
        ("%2e%2e%2fetc%2Fpasswd", "passwd"),
        ("x%0D%0Ay%00.pdf", "xy.pdf"),
        ("скидка 50%20.pdf", "скидка 50%20.pdf"),
        ("50% off.pdf", "50% off.pdf"),
        ("%FF%FE.pdf", "%FF%FE.pdf"),
        ("", "file"),
        ("  ", "file"),
        (None, "file"),
    ],
)
def test_a_name_is_shown_as_given_without_its_path_or_control_characters(given, shown):
    assert shown_name(given) == shown


def test_a_name_typed_on_a_mac_is_one_with_the_same_name_typed_elsewhere():
    assert shown_name(unicodedata.normalize("NFD", "Чертёж йод.pdf")) == "Чертёж йод.pdf"


def test_a_long_name_keeps_its_end_and_fits_the_column():
    shown = shown_name("я" * 400 + ".pdf")

    assert len(shown) == 255 and shown.endswith("я.pdf")


@pytest.mark.parametrize("given", ["Чертёж стола.pdf", quote("Чертёж стола.pdf")])
async def test_an_upload_answers_the_shown_name_and_stores_under_latin_letters(given, monkeypatch):
    written: list[str] = []
    monkeypatch.setattr(upload_module, "upload_bytes", lambda path, raw, content_type: written.append(path) or path)
    file = UploadFile(
        file=BytesIO(PDF),
        filename=given,
        headers=Headers({"content-type": "application/pdf"}),
    )

    result = await upload_to_storage(file, path_builder=lambda safe, _: f"docs/{safe}")

    assert result.name == "Чертёж стола.pdf"
    assert written == ["docs/_.pdf"] and result.url == "docs/_.pdf"
