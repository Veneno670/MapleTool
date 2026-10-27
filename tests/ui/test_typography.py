from PySide6.QtCore import Qt
from PySide6.QtGui import QTextDocument
from PySide6.QtWidgets import QLabel

from src.ui.theme import label


def document(widget):
    result = QTextDocument()
    result.setHtml(QLabel.text(widget))
    return result


def test_dynamic_plain_text_stays_literal_with_line_spacing(app):
    widget = label("first")
    value = '<b>literal</b> & data\nsecond line'
    widget.setText(value)
    assert widget.text() == value
    assert widget.textFormat() == Qt.TextFormat.PlainText
    rendered = document(widget)
    assert rendered.toPlainText() == value
    assert rendered.begin().blockFormat().lineHeight() == 21
    widget.clear()
    assert widget.text() == ""
    assert document(widget).toPlainText() == ""


def test_explicit_rich_heading_retains_markup_and_title_spacing(app):
    widget = label("Heading", "hero")
    widget.setTextFormat(Qt.TextFormat.RichText)
    widget.setText('Maple<span style="color:#58dbc2">Tool</span>')
    assert document(widget).toPlainText() == "MapleTool"
    assert document(widget).begin().blockFormat().lineHeight() == 28
    widget.setTextFormat(Qt.TextFormat.PlainText)
    assert document(widget).toPlainText() == widget.text()
