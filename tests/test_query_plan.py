"""Compare the deployed enrollment SQL with and without its performance index."""

import json
import os
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from course_selection.db import ENROLLMENT_STATS, connect
from course_selection.init_db import SEED, initialize

INDEX = "selection_course_status"


def _observe(db, parameters):
    return {
        "plan": [row["detail"] for row in db.execute("EXPLAIN QUERY PLAN " + ENROLLMENT_STATS, parameters)],
        "rows": [dict(row) for row in db.execute(ENROLLMENT_STATS, parameters)],
    }


class QueryPlanRegression(unittest.TestCase):
    def test_covering_index_comparison(self):
        date_used = date(2026, 12, 7)
        with TemporaryDirectory() as directory:
            path = initialize(Path(directory) / "analysis.sqlite", "analysis", date_used)
            with closing(connect(path)) as db:
                index_sql = db.execute(
                    "SELECT sql FROM sqlite_schema WHERE name = ?", (INDEX,)
                ).fetchone()[0]
                integrity_index = "selection_one_active_pair"
                parameters = {"codes_json": json.dumps(["P001", "P050", "P097"])}
                evidence = {"sqlite": db.execute("SELECT sqlite_version()").fetchone()[0],
                            "fixture_date": date_used.isoformat(), "fixture_seed": SEED,
                            "selection_rows": db.execute("SELECT COUNT(*) FROM selection").fetchone()[0],
                            "query": "course_selection/sql/enrollment_stats.sql",
                            "parameters": parameters, "index_sql": index_sql, "conditions": {}}
                for automatic in (1, 0):
                    # Both arms of each comparison use the same database, parameter,
                    # connection settings and freshly computed optimizer statistics.
                    db.execute(f"PRAGMA automatic_index = {automatic}")
                    db.execute("DROP INDEX selection_course_status")
                    db.execute("ANALYZE")
                    before = _observe(db, parameters)
                    db.execute(index_sql)
                    db.execute("ANALYZE")
                    after = _observe(db, parameters)
                    self.assertEqual(before["rows"], after["rows"])
                    self.assertEqual([r["course_code"] for r in after["rows"]], ["P001", "P050", "P097"])
                    empty = after["rows"][-1]
                    self.assertEqual((empty["confirmed"], empty["pending"]), (0, 0))
                    self.assertTrue(db.execute("SELECT 1 FROM sqlite_schema WHERE name = ?",
                                               (integrity_index,)).fetchone())
                    evidence["conditions"][f"automatic_index={automatic}"] = {
                        "before_plan": before["plan"], "after_plan": after["plan"],
                        "identical_results": after["rows"],
                    }
        output = os.environ.get("ENROLLMENT_QUERY_PLAN_EVIDENCE")
        if output:
            Path(output).write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
