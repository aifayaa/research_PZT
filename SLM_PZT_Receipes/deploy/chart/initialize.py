"""Create a real 90-pair draft from verified baseline, with collection CLOSED."""
import sys
from datetime import datetime, timezone
from pathlib import Path

from pzt_experiment.cloud import load_config
from pzt_experiment.cloud_store import CloudStore
from pzt_experiment.configuration import seed_draft, freeze, preview
from pzt_experiment.io import read_json
from pzt_experiment.workbench import atomic_json

config = load_config(Path(sys.argv[1]))
root = Path(config["data"])
store = CloudStore(root, config["secret"])
workspace = root / "workbench"
workspace.mkdir(parents=True, exist_ok=True)
if (workspace / "versions.json").exists():
    raise SystemExit("Already initialized; refusing to overwrite existing studies")
draft = seed_draft(Path(config["seed_pool"]))
draft["settings"]["title"] = "Chart — protocole initial 90 paires"
if len(sys.argv) > 2:
    language_pack = read_json(Path(sys.argv[2]))
    if language_pack["language"] != "fr" or language_pack["numeric_discrepancies"]:
        raise SystemExit("Invalid French pack; inspect translation discrepancies")
    draft["settings"]["recipe_language"] = "fr"
    draft["translations"] = language_pack["translations"]
    draft["settings"]["title"] = "Chart — recettes en français, 90 paires"
identifier = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + "-initial"
manifest = freeze(draft, Path(config["baseline"]), Path(config["verification"]), workspace / "versions" / identifier / "pool", reason="Préproduction Cognito ; formulation neutre ; aucun recrutement autorisé")
version = dict(id=identifier, title=draft["settings"]["title"], reason="Version initiale fermée", protocol_hash=manifest["protocol_hash"], kind="research", **preview(draft))
atomic_json(workspace / "experience.json", draft)
atomic_json(workspace / "versions.json", {"active":identifier, "versions":[version]})
store.register_study(identifier, "research")
print("Initialized closed study:", identifier)
