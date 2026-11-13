"""Check pretrial setup and observer completion without AWS changes."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import automate_full_cluster_trial as automation


class PretrialTests(unittest.TestCase):
    def test_missing_argocd_is_installed_with_disabled_application(self):
        app = {"spec": {"source": {"targetRevision": automation.REVISION,
                                   "repoURL": "https://github.com/RKVIBHANSHU27/gitops-terraform-kubernetes-dr.git",
                                   "path": "kubernetes", "directory": {"include": "app.yaml"}},
                        "destination": {"server": "https://kubernetes.default.svc",
                                        "namespace": "thesis-dr"},
                        "syncPolicy": {"automated": {"enabled": True, "selfHeal": True}}}}
        calls = []

        def run(*args, capture=False):
            calls.append(args)
            if "--dry-run=client" in args:
                return json.dumps(app)
            return "" if capture else None

        with tempfile.TemporaryDirectory() as temp, \
                patch.object(automation, "run", side_effect=run), \
                patch.object(automation.Path, "home", return_value=Path(temp)), \
                patch.object(automation.getpass, "getpass", return_value="test-repo-token"), \
                patch.object(automation.subprocess, "run") as create:
            automation.prepare_old_cluster()
            self.assertFalse((Path(temp) / "recovery-control/.pretrial-repo-token").exists())
        self.assertTrue(any("monitoring/node-exporter.yaml" in c for c in calls))
        self.assertTrue(any("scripts/install-argocd.sh" in c for c in calls))
        self.assertTrue(any("scripts/prepare-argocd-repo.sh" in c for c in calls))
        created = json.loads(create.call_args.kwargs["input"])
        self.assertEqual(created["spec"]["syncPolicy"]["automated"],
                         {"enabled": False, "selfHeal": False})


if __name__ == "__main__":
    unittest.main()
