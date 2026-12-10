import json

from modules import reference_graph


def _flows(tmp_path, rows):
    path = tmp_path / "conn.jsonl"
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    return path


def test_build_graph_and_ranking(tmp_path):
    path = _flows(
        tmp_path,
        [
            {"src": "10.0.0.5", "dst": "10.0.0.10", "port": 445, "proto": "tcp", "bytes": 100},
            {"src": "10.0.0.6", "dst": "10.0.0.10", "port": 389, "proto": "tcp", "bytes": 50},
            {"src": "10.0.0.10", "dst": "10.0.0.20", "port": 88, "proto": "tcp", "bytes": 10},
            {"src": "10.0.0.5", "dst": "10.0.0.5"},
        ],
    )
    graph = reference_graph.build_graph(reference_graph.read_flow_rows(path))
    ranking = reference_graph.centrality_ranking(graph, top_k=3)
    assert ranking[0]["node"] == "host:10.0.0.10"
    assert ranking[0]["centrality"] > 0
    out = reference_graph.write_crown_jewels(ranking, tmp_path / "crown.json")
    data = json.loads(out.read_text())
    assert "host:10.0.0.10" in data["hosts"]


def test_read_zeek_conn(tmp_path):
    path = tmp_path / "conn.log"
    path.write_text(
        "#separator \\x09\n"
        "#fields\tts\tid.orig_h\tid.orig_p\tid.resp_h\tid.resp_p\tproto\torig_bytes\tresp_bytes\n"
        "1.0\t10.0.0.5\t50000\t10.0.0.10\t445\ttcp\t100\t50\n"
        "bad line\n",
        encoding="utf-8",
    )
    rows = reference_graph.read_flows(path)
    assert rows == [
        {"ts": "1.0", "src": "10.0.0.5", "dst": "10.0.0.10", "port": "445", "proto": "tcp", "bytes": 150.0}
    ]


def test_salt_pseudonymises_hosts(tmp_path):
    path = _flows(tmp_path, [{"src": "10.0.0.5", "dst": "10.0.0.10"}])
    raw = reference_graph.rank_flows(path)
    salted = reference_graph.rank_flows(path, salt="s")
    assert any("10.0.0.5" in row["node"] for row in raw)
    assert not any("10.0.0.5" in row["node"] for row in salted)


def test_diff_against_engagement():
    ranking = [{"node": "host:a"}, {"node": "host:b"}]
    diff = reference_graph.diff_against_engagement(ranking, ["host:b", "host:c"])
    assert diff == {
        "shared": ["host:b"],
        "reference_only": ["host:a"],
        "engagement_only": ["host:c"],
    }
