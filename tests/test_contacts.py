import pytest

from gmail_merge.contacts import CsvError, is_valid_email, load_contacts, parse_contacts


def test_basic_csv():
    result = parse_contacts("email,first_name,company\nana@example.com,Ana,Acme\n")
    assert len(result) == 1
    contact = result.contacts[0]
    assert contact.email == "ana@example.com"
    assert contact.fields == {"email": "ana@example.com", "first_name": "Ana", "company": "Acme"}
    assert result.warnings == []


def test_headers_are_normalized_and_values_trimmed():
    result = parse_contacts("E-mail , First Name,Company Name\n ana@example.com , Ana , Acme \n")
    assert result.contacts[0].fields == {
        "e_mail": "ana@example.com",
        "first_name": "Ana",
        "company_name": "Acme",
        "email": "ana@example.com",
    }


@pytest.mark.parametrize("sep", [";", "\t", "|"])
def test_other_delimiters_are_detected(sep):
    text = sep.join(["email", "first_name"]) + "\n" + sep.join(["bo@example.org", "Bo"]) + "\n"
    result = parse_contacts(text)
    assert result.contacts[0].fields["first_name"] == "Bo"


def test_quoted_values_with_commas_and_newlines():
    text = 'email,company,note\nana@example.com,"Acme, Inc.","line one\nline two"\n'
    fields = parse_contacts(text).contacts[0].fields
    assert fields["company"] == "Acme, Inc."
    assert fields["note"] == "line one\nline two"


def test_bom_is_ignored():
    result = parse_contacts("﻿email,first_name\nana@example.com,Ana\n")
    assert result.columns[0] == "email"


def test_missing_email_column_is_an_error():
    with pytest.raises(CsvError, match="no email column"):
        parse_contacts("name,company\nAna,Acme\n")


def test_empty_file_is_an_error():
    with pytest.raises(CsvError, match="empty"):
        parse_contacts("   \n")


def test_duplicate_columns_are_an_error():
    with pytest.raises(CsvError, match="duplicate column"):
        parse_contacts("email,Name,name\na@example.com,A,B\n")


def test_bad_rows_are_skipped_with_warnings():
    text = (
        "email,first_name\n"
        "ana@example.com,Ana\n"
        ",NoEmail\n"
        "not-an-email,Bad\n"
        "ANA@example.com,Duplicate\n"
        "\n"
        "bo@example.org,Bo,extra\n"
    )
    result = parse_contacts(text)
    assert [c.email for c in result] == ["ana@example.com", "bo@example.org"]
    assert len(result.warnings) == 4
    assert any("line 3" in w and "no email" in w for w in result.warnings)
    assert any("invalid email" in w for w in result.warnings)
    assert any("duplicate email" in w for w in result.warnings)
    assert any("extra values" in w for w in result.warnings)


def test_short_rows_get_empty_values():
    result = parse_contacts("email,first_name,company\nana@example.com,Ana\n")
    assert result.contacts[0].fields["company"] == ""


def test_first_name_derived_from_name_column():
    result = parse_contacts("email,name\nana@example.com,Ana Maria Lopez\nbo@example.org,\n")
    assert result.contacts[0].fields["first_name"] == "Ana"
    assert result.contacts[1].fields["first_name"] == ""
    assert "first_name" in result.columns


def test_alternative_email_column_name():
    result = parse_contacts("Email Address,first_name\nana@example.com,Ana\n")
    assert result.contacts[0].email == "ana@example.com"
    assert result.contacts[0].fields["email"] == "ana@example.com"


@pytest.mark.parametrize(
    "address,ok",
    [
        ("a@example.com", True),
        ("first.last+tag@sub.example.co.uk", True),
        ("no-at-sign.example.com", False),
        ("a@b", False),
        ("a b@example.com", False),
        ("a@example.com,b@example.com", False),
    ],
)
def test_email_validation(address, ok):
    assert is_valid_email(address) is ok


def test_load_contacts_from_file(tmp_path):
    path = tmp_path / "c.csv"
    path.write_text("email,first_name\nana@example.com,Ana\n", encoding="utf-8")
    assert len(load_contacts(path)) == 1


def test_load_contacts_cp1252_fallback(tmp_path):
    path = tmp_path / "c.csv"
    path.write_bytes("email,first_name\nana@example.com,Jos\xe9\n".encode("cp1252"))
    assert load_contacts(path).contacts[0].fields["first_name"] == "José"


def test_load_contacts_missing_file(tmp_path):
    with pytest.raises(CsvError, match="not found"):
        load_contacts(tmp_path / "nope.csv")
