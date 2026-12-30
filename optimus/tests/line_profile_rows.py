# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Line-profiling result rows shared by the analyzer and renderer tests."""

import json
from types import SimpleNamespace


def _fn(dotted, qualname, file, lines):
	"""One ``results_json`` entry; ``lines`` are ``(lineno, content, hits, total_ms)``."""
	return {
		"dotted_path": dotted, "qualname": qualname, "file": file,
		"lines": [
			{"lineno": n, "content": content, "content_hash": f"h{n}", "hits": hits,
				"total_ms": ms, "per_hit_us": (ms * 1000 / hits) if hits else 0.0}
			for n, content, hits, ms in lines
		],
	}


def _run(run_uuid, results, total_ms):
	"""One ``phase_2_runs`` child row holding ``results``."""
	return SimpleNamespace(run_uuid=run_uuid, status="Ready", started_at="2026-05-07 12:00:00",
		ended_at="2026-05-07 12:01:00", total_ms=total_ms, picks_json="[]", warnings_json=None,
		results_json=json.dumps(results))
