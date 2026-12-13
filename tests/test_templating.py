import pytest

from gmail_merge.templating import (
    EmailTemplate,
    MissingFieldsError,
    find_placeholders,
    html_to_text,
    load_template,
    missing_fields,
    normalize_key,
    parse_template_text,
    render,
    render_html,
)

DATA = {"first_name": "Ana", "company": "Acme", "role": ""}


def test_render_fills_placeholders():
    assert render("Hi {{first_name}} at {{company}}!", DATA) == "Hi Ana at Acme!"


def test_render_allows_spaces_inside_braces():
    assert render("Hi {{  first_name  }}", DATA) == "Hi Ana"


@pytest.mark.parametrize("key", ["First Name", "first-name", "FIRST_NAME", " first name "])
def test_keys_are_normalized_like_csv_headers(key):
    assert render("{{" + key + "}}", DATA) == "Ana"


def test_default_used_when_value_missing_or_blank():
    assert render("{{role|a leader}} / {{city | your city}}", DATA) == "a leader / your city"


def test_quoted_default_can_contain_commas_and_spaces():
    assert render('{{city|"Paris, France"}}', DATA) == "Paris, France"
    assert render("{{city|' x '}}", DATA) == " x "


def test_default_not_used_when_value_present():
    assert render("{{company|nobody}}", DATA) == "Acme"


def test_strict_mode_raises_on_missing_value():
    with pytest.raises(MissingFieldsError) as info:
        render("{{first_name}} {{city}} {{role}}", DATA)
    assert info.value.fields == {"city", "role"}


def test_non_strict_mode_renders_missing_as_empty():
    assert render("Hi {{city}}!", DATA, strict=False) == "Hi !"


def test_missing_fields_ignores_fields_with_defaults():
    assert missing_fields("{{a}} {{b|x}} {{first_name}}", DATA) == {"a"}


def test_find_placeholders():
    found = find_placeholders("{{ A }} {{b|c}}")
    assert [(p.key, p.default) for p in found] == [("a", None), ("b", "c")]


def test_text_without_placeholders_is_untouched():
    text = "Price: {not a placeholder} and { {x} }"
    assert render(text, {}) == text


def test_html_render_escapes_values():
    data = {"company": "<script>alert(1)</script> & Co"}
    out = render_html("<b>{{company}}</b>", data)
    assert out == "<b>&lt;script&gt;alert(1)&lt;/script&gt; &amp; Co</b>"


def test_plain_render_does_not_escape():
    assert render("{{company}}", {"company": "A & B"}) == "A & B"


def test_normalize_key():
    assert normalize_key("  E-mail Address ") == "e_mail_address"


def test_parse_template_with_subject():
    subject, body = parse_template_text("Subject: Hi {{first_name}}\n\nBody line\n")
    assert subject == "Hi {{first_name}}"
    assert body == "Body line\n"


def test_parse_template_handles_windows_newlines_and_case():
    subject, body = parse_template_text("SUBJECT: Hello\r\n\r\nLine 1\r\nLine 2")
    assert subject == "Hello"
    assert body == "Line 1\nLine 2"


def test_parse_template_without_subject():
    assert parse_template_text("Just a body") == (None, "Just a body")


def test_email_template_render_and_missing():
    tpl = EmailTemplate(subject="For {{company}}", text="Hi {{first_name}}", html="<p>{{city}}</p>")
    assert tpl.missing(DATA) == {"city"}
    out = tpl.render({**DATA, "city": "Oslo"})
    assert (out.subject, out.text, out.html) == ("For Acme", "Hi Ana", "<p>Oslo</p>")


def test_subject_newlines_are_collapsed():
    tpl = EmailTemplate(subject="Hi {{x}}", text="body")
    assert tpl.render({"x": "a\nBcc: evil@example.com"}).subject == "Hi a Bcc: evil@example.com"


def test_html_only_template_gets_text_fallback():
    tpl = EmailTemplate(subject="s", text="", html="<p>Hi <b>{{first_name}}</b></p><p>Bye</p>")
    out = tpl.render(DATA)
    assert out.text == "Hi Ana\nBye\n"


def test_html_to_text_keeps_links():
    text = html_to_text('<p>See <a href="https://example.com">site</a></p><br>end')
    assert "site (https://example.com)" in text
    assert text.strip().endswith("end")


def test_load_template_files(tmp_path):
    txt = tmp_path / "t.txt"
    txt.write_text("﻿Subject: Hello\n\nBody", encoding="utf-8")
    html = tmp_path / "t.html"
    html.write_text("<p>Body</p>", encoding="utf-8")
    tpl = load_template(txt, html)
    assert tpl.subject == "Hello"
    assert tpl.text == "Body"
    assert tpl.html == "<p>Body</p>"


def test_load_template_rejects_empty(tmp_path):
    empty = tmp_path / "e.txt"
    empty.write_text("Subject: x\n\n   ", encoding="utf-8")
    with pytest.raises(ValueError):
        load_template(empty)
