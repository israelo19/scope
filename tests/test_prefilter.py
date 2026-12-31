from scope.outline import outline
from scope.prefilter import extract_terms, rank
from scope.repomap import SourceFile


def files(**contents):
    out = {}
    for name, text in contents.items():
        path = name.replace("__", "/") + ".py"
        out[path] = SourceFile(path, text, outline=outline(path, text))
    return out


def test_terms_keep_identifiers_and_drop_filler():
    terms = extract_terms("Please fix the retry_count bug in parseConfig when users paginate")
    assert terms["retry_count"] > terms["paginat"]
    assert "parseconfig" in terms
    assert not {"fix", "please", "the", "bug", "users"} & terms.keys()


def test_subword_boundaries():
    found = rank(
        files(a="class RateLimiter: ...", b="rate_limit = 1", c="def generate(): separate()"),
        "rate",
    )
    assert {m.path for m in found} == {"a.py", "b.py"}


def test_inflections_match():
    assert rank(files(a="def paginate(): ..."), "broken pagination")[0].path == "a.py"


def test_rare_terms_outrank_common_ones():
    repo = files(**{f"m{i}": "request = 1\n" * 5 for i in range(20)}, target="webhook = request")
    assert rank(repo, "webhook request")[0].path == "target.py"


def test_file_name_counts_even_without_a_body_match():
    assert rank(files(billing__invoice="x = 1", other="y = 2"), "invoice")[0].path == (
        "billing/invoice.py"
    )


def test_length_changing_unicode_does_not_crash():
    assert rank(files(a="İİİ webhook"), "webhook")[0].path == "a.py"


def test_no_matches_is_an_empty_list():
    assert rank(files(a="x = 1"), "zebra") == []
    assert rank(files(a="x = 1"), "fix the bug") == []
