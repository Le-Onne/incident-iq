"""A tiny stand-in for Prometheus' query_range API, fed with the simulator's OpenMetrics export.

It parses the exposition text the way promtool would and answers the one query shape the backend sends,
including Prometheus' JSON encoding (string values, float unix timestamps). Enough to test the backend
without Docker; the integration tests run the real thing.
"""

from __future__ import annotations

import re
import urllib.parse

_SAMPLE = re.compile(r'^(?P<name>[a-zA-Z_:][a-zA-Z0-9_:]*)\{(?P<labels>[^}]*)\} (?P<value>\S+) (?P<ts>\S+)$')
_LABEL = re.compile(r'(\w+)="((?:[^"\\]|\\.)*)"')


def parse_openmetrics(text: str) -> dict[tuple, list[tuple[float, float]]]:
    lines = text.splitlines()
    assert lines[-1] == "# EOF", "OpenMetrics must end with # EOF"
    series: dict[tuple, list[tuple[float, float]]] = {}
    seen_families: list[str] = []
    for line in lines[:-1]:
        if line.startswith("#"):
            kind, name = line.split()[1:3]
            if kind == "TYPE":
                assert name not in seen_families, f"family {name} is not contiguous"
                seen_families.append(name)
            continue
        m = _SAMPLE.match(line)
        assert m, f"bad sample line: {line}"
        assert m["name"] == seen_families[-1], "sample outside its family"
        labels = tuple(sorted(_LABEL.findall(m["labels"])))
        key = (("__name__", m["name"]), *labels)
        points = series.setdefault(key, [])
        ts = float(m["ts"])
        assert not points or ts > points[-1][0], "timestamps must increase"
        points.append((ts, float(m["value"])))
    return series


class FakePrometheus:
    def __init__(self, openmetrics: str):
        self.series = parse_openmetrics(openmetrics)
        self.requests: list[str] = []

    def __call__(self, url: str) -> dict:
        self.requests.append(url)
        parsed = urllib.parse.urlparse(url)
        assert parsed.path == "/api/v1/query_range"
        q = dict(urllib.parse.parse_qsl(parsed.query))
        matchers = dict(_LABEL.findall(q["query"].replace("=~", "=")))
        name_re = re.compile(matchers.pop("__name__"))
        start, end = float(q["start"]), float(q["end"])
        step = float(q["step"].rstrip("s"))
        result = []
        for key, points in self.series.items():
            labels = dict(key)
            if not name_re.fullmatch(labels["__name__"]) or any(labels.get(k) != v for k, v in matchers.items()):
                continue
            values, t, i = [], start, 0
            while t <= end + 1e-9:
                while i + 1 < len(points) and points[i + 1][0] <= t:
                    i += 1
                if points[i][0] <= t and t - points[i][0] <= 300:  # 5 minute lookback
                    values.append([t, repr(points[i][1]).removesuffix(".0")])
                t += step
            if values:
                result.append({"metric": labels, "values": values})
        return {"status": "success", "data": {"resultType": "matrix", "result": result}}
