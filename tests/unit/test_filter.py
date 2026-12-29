import pytest

from carddav_mcp.davxml import PropFilter, XmlValueError, search_body
from carddav_mcp.errors import ToolInputError
from carddav_mcp.filter import And, Leaf, Or, build_filter, fields_of, matches, plan_server_filter
from tests.unit.cards import card

ADA = card(
    "FN:Ada Lovelace",
    "ORG:Analytical Engines;Research",
    "EMAIL;TYPE=WORK:ada@example.net",
    "NOTE:First programmer.",
    "CATEGORIES:history,maths",
)


def finds(on, **condition) -> bool:
    node = build_filter(**condition)
    assert node is not None
    return matches(on, node)


def plan(**condition):
    node = build_filter(**condition)
    assert node is not None
    return plan_server_filter(node)


def test_no_condition_at_all_is_none():
    assert build_filter() is None
    assert build_filter("   ") is None


def test_the_words_of_a_query_match_in_any_order_and_field():
    assert finds(card("FN:Meier Laura"), query="Laura Meier")
    assert not finds(card("FN:Meier Hanna"), query="Laura Meier")
    assert finds(card("FN:Ada", "ORG:Navy"), query="ada navy")


def test_a_query_of_too_many_words_is_refused():
    with pytest.raises(ToolInputError, match="at most 8"):
        build_filter("a b c d e f g h i")


def test_the_fields_a_filter_reads_are_collected():
    node = build_filter("x", ["FN"], every=[Leaf("NOTE", "exists")], none=[Leaf("URL", "exists")])
    assert node is not None
    assert sorted(fields_of(node)) == ["FN", "NOTE", "URL"]


@pytest.mark.parametrize(
    ("op", "value", "expected"),
    [
        ("contains", "LOVE", True),
        ("equals", "ada lovelace", True),
        ("equals", "ada", False),
        ("starts_with", "ada", True),
        ("ends_with", "lace", True),
        ("ends_with", "ada", False),
    ],
)
def test_text_operators_ignore_the_case(op, value, expected):
    assert finds(ADA, every=[Leaf("FN", op, value)]) is expected


def test_any_value_of_a_list_and_any_component_counts():
    assert finds(ADA, every=[Leaf("CATEGORIES", "equals", "maths")])
    assert finds(ADA, every=[Leaf("ORG", "equals", "research")])


def test_exists_and_missing():
    assert finds(ADA, every=[Leaf("NOTE", "exists")])
    assert not finds(ADA, every=[Leaf("URL", "exists")])
    assert finds(ADA, every=[Leaf("URL", "missing")])
    assert not finds(ADA, every=[Leaf("NOTE", "missing")])


def test_all_any_and_none_are_combined():
    ada, programmer = Leaf("FN", "contains", "ada"), Leaf("NOTE", "contains", "programmer")
    assert finds(ADA, every=[ada], some=[Leaf("FN", "contains", "zzz"), programmer], none=[Leaf("URL", "exists")])
    assert not finds(ADA, every=[ada], some=[Leaf("FN", "contains", "zzz")])
    assert not finds(ADA, every=[ada], none=[programmer])
    # "No value matches", and not "some value does not match".
    assert not finds(ADA, none=[Leaf("CATEGORIES", "equals", "maths")])


def test_a_zero_width_space_does_not_hide_a_card():
    assert finds(card("FN:Ad\u200ba Zero"), query="ada zero")


@pytest.mark.parametrize("stored", ["19900415", "1990-04-15", "1990-4-15", "--0415", "--04-15"])
def test_a_birthday_is_found_in_every_spelling(stored):
    on = card(f"BDAY:{stored}")
    assert finds(on, every=[Leaf("BDAY", "contains", "0415")])
    assert finds(on, every=[Leaf("BDAY", "contains", "04-15")])
    assert not finds(on, every=[Leaf("BDAY", "contains", "0416")])


@pytest.mark.parametrize(
    ("op", "value", "stored", "expected"),
    [
        ("starts_with", "1990", "1990-04-15", True),
        ("starts_with", "1990", "--0415", False),
        ("equals", "1990-04-15", "19900415", True),
        ("ends_with", "15", "--04-15", True),
        # 4 December is not 1 April 2012, although the digits occur in it.
        ("contains", "1204", "2012-04-01", False),
        ("contains", "2012", "2012-04-01", True),
    ],
)
def test_dates_are_compared_as_digits(op, value, stored, expected):
    assert finds(card(f"BDAY:{stored}"), every=[Leaf("BDAY", op, value)]) is expected


def test_a_date_in_words_is_compared_as_text():
    assert finds(card("BDAY;VALUE=text:Advent"), every=[Leaf("BDAY", "contains", "advent")])


@pytest.mark.parametrize(
    ("op", "value", "stored", "expected"),
    [
        ("contains", "089 123456", "+49 89 123-456", True),
        ("contains", "0049 89 123456", "+49 89 123456", True),
        ("equals", "+49 (0)89 123456", "+49 89 123456", True),
        ("ends_with", "0123456", "+49 89 123456", True),
        ("starts_with", "+49 89", "0049 89 1234", True),
        ("starts_with", "089 12", "+49 89 1234", False),
        ("equals", "1234", "12345", False),
        ("contains", "+49 171 123456", "+49 (0)171 123456", True),
        # Without its prefix nothing but a zero was left of it.
        ("contains", "0000", "+49 30 1234", False),
        # Fewer digits than a phone number has are text.
        ("contains", "12-3", "12 3", False),
    ],
)
def test_phone_numbers_are_compared_as_digits(op, value, stored, expected):
    assert finds(card(f"TEL:{stored}"), every=[Leaf("TEL", op, value)]) is expected


def test_a_query_that_is_one_phone_number_matches_as_one():
    assert finds(card("TEL:+49 89 123456"), query="089 123456")
    assert not finds(card("TEL:+49 89 123456"), query="089 123457")


# --- What the server is asked --------------------------------------------------------------------------------------


def test_a_single_condition_is_sent_exactly():
    sent = plan(every=[Leaf("TITLE", "starts_with", "Co")])
    assert sent is not None
    assert (sent.test, sent.exact, sent.filters) == ("allof", True, [PropFilter("TITLE", "starts-with", "Co")])


def test_all_and_any_are_sent_exactly():
    leaves = [Leaf("TITLE", "contains", "a"), Leaf("NOTE", "exists")]
    every, some = plan(every=leaves), plan(some=leaves)
    assert every is not None
    assert some is not None
    assert (every.test, every.exact, some.test, some.exact) == ("allof", True, "anyof", True)


def test_a_query_of_one_word_is_one_anyof():
    sent = plan(query="ada")
    assert sent is not None
    assert (sent.test, len(sent.filters), sent.exact) == ("anyof", 5, True)


def test_a_query_of_several_words_is_narrowed_to_the_first_and_not_exact():
    sent = plan(query="laura meier")
    assert sent is not None
    assert (sent.test, sent.exact, {entry.term for entry in sent.filters}) == ("anyof", False, {"laura"})


def test_a_mixed_filter_sends_the_plain_conditions_and_keeps_the_rest():
    sent = plan(
        every=[Leaf("TITLE", "contains", "lead")],
        some=[Leaf("NOTE", "contains", "a"), Leaf("URL", "exists")],
        none=[Leaf("EMAIL", "exists")],
    )
    assert sent is not None
    assert (sent.test, sent.exact, len(sent.filters)) == ("allof", False, 1)


@pytest.mark.parametrize(
    "condition",
    [
        {"none": [Leaf("FN", "contains", "a")]},
        {"every": [Leaf("BDAY", "contains", "0415")]},
        {"every": [Leaf("TEL", "contains", "+49 89 1")]},
        {"some": [Leaf("FN", "contains", "a"), Leaf("BDAY", "contains", "04")]},
        {"every": [Leaf("ORG", "equals", "Research")]},
        {"every": [Leaf("NOTE", "contains", "a, b")]},
        {"every": [Leaf("NOTE", "contains", "a;b")]},
        {"every": [Leaf("NOTE", "contains", "a\\b")]},
    ],
)
def test_what_a_server_may_answer_differently_is_not_sent(condition):
    assert plan(**condition) is None


def test_existence_and_contains_are_sent_where_the_text_is_not():
    birthday, organization = plan(every=[Leaf("BDAY", "exists")]), plan(every=[Leaf("ORG", "contains", "Research")])
    assert birthday is not None
    assert birthday.exact
    assert organization is not None


def test_an_or_of_ands_is_sent_as_a_superset():
    sent = plan_server_filter(
        Or(
            (
                And((Leaf("ORG", "contains", "acme"), Leaf("BDAY", "contains", "0415"))),
                Leaf("TITLE", "contains", "ceo"),
            )
        )
    )
    assert sent is not None
    assert not sent.exact
    assert sorted(entry.field for entry in sent.filters) == ["ORG", "TITLE"]


def test_the_request_body_for_a_plan():
    body = search_body(
        [PropFilter("TITLE", "starts-with", "a<b"), PropFilter("URL", "exists", ""), PropFilter("NOTE", "missing", "")],
        test="allof",
    )
    assert '<C:filter test="allof">' in body
    assert '<C:prop-filter name="URL"/>' in body
    assert "<C:is-not-defined/>" in body
    assert 'match-type="starts-with">a&lt;b</C:text-match>' in body
    # No term reaches the body for a filter that has none.
    assert body.count("<C:text-match") == 1


def test_a_line_break_in_a_term_is_refused():
    with pytest.raises(XmlValueError, match="control characters"):
        search_body([PropFilter("FN", "equals", "a\r\nb")])
