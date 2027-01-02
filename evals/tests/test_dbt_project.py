import re
import unittest
from pathlib import Path

import yaml

from agents_schema_evals.generator import AS_OF

PROJECT = Path(__file__).resolve().parents[1] / "dbt_project"
MARTS = PROJECT / "models" / "marts"
STAGING = PROJECT / "models" / "staging"


def _documented(directory: Path) -> dict[str, dict]:
    models = {}
    for path in directory.glob("*.yml"):
        for model in yaml.safe_load(path.read_text())["models"]:
            models[model["name"]] = model
    return models


class DbtProjectTests(unittest.TestCase):
    def test_every_model_file_is_documented_and_every_documented_model_has_a_file(self):
        for directory in (MARTS, STAGING):
            files = {p.stem for p in directory.glob("*.sql")}
            self.assertEqual(files, set(_documented(directory)), directory.name)

    def test_every_model_has_a_description(self):
        for directory in (MARTS, STAGING):
            for name, model in _documented(directory).items():
                self.assertTrue((model.get("description") or "").strip(), name)

    def test_every_mart_says_whether_it_is_certified_or_deprecated(self):
        for name, model in _documented(MARTS).items():
            meta = model["config"]["meta"]
            self.assertTrue(meta.get("certified") or meta.get("deprecated"), name)

    def test_the_deprecated_mart_names_its_replacement(self):
        meta = _documented(MARTS)["fct_invoices_v1"]["config"]["meta"]
        self.assertTrue(meta["deprecated"])
        self.assertEqual(meta["replaced_by"], "analytics.invoices")

    def test_documented_columns_exist_in_the_model_sql(self):
        for directory in (MARTS, STAGING):
            for name, model in _documented(directory).items():
                sql = (directory / f"{name}.sql").read_text()
                for column in model.get("columns", []):
                    self.assertRegex(sql, rf"\b{re.escape(column['name'])}\b", f"{name}.{column['name']}")

    def test_the_as_of_date_matches_the_generator(self):
        project = yaml.safe_load((PROJECT / "dbt_project.yml").read_text())
        self.assertEqual(project["vars"]["as_of"], AS_OF.isoformat())

    def test_models_land_in_the_schemas_the_descriptions_name(self):
        project = yaml.safe_load((PROJECT / "dbt_project.yml").read_text())["models"]["saas_eval"]
        self.assertEqual(project["staging"]["+schema"], "staging")
        self.assertEqual(project["marts"]["+schema"], "analytics")


if __name__ == "__main__":
    unittest.main()
