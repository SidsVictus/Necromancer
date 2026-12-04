from necromancer.github.graphql_client import build_graphql_query, format_file_tree


class TestFormatTree:
    def test_dirs_sort_first_with_slash(self):
        entries = [
            {"name": "README.md", "type": "BLOB"},
            {"name": "src", "type": "TREE"},
            {"name": "app.py", "type": "blob"},
            {"name": "tests", "type": "tree"},
        ]
        assert format_file_tree(entries) == "src/, tests/, README.md, app.py"

    def test_limit_appends_overflow_note(self):
        entries = [{"name": f"f{i}", "type": "BLOB"} for i in range(6)]
        assert format_file_tree(entries, limit=3) == "f0, f1, f2 (+3 more)"

    def test_empty_returns_none(self):
        assert format_file_tree([]) is None
        assert format_file_tree(None) is None

    def test_unknown_type_treated_as_file(self):
        assert format_file_tree([{"name": "weird", "type": "SUBMODULE"}]) == "weird"


class TestBuildQuery:
    def test_query_asks_for_tree_and_topics(self):
        query = build_graphql_query()
        assert "defaultBranchRef" in query
        assert "repositoryTopics" in query
        assert "entries" in query
