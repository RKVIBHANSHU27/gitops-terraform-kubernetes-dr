"""Offline tests for the common configuration checker."""
import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import verify_configuration as check


# Minimal manifests let tests change one setting at a time.
def fixture():
    def resource(kind, name, spec):
        return {"apiVersion": "apps/v1" if kind == "Deployment" else "v1", "kind": kind,
                "metadata": {"namespace": "thesis-dr", "name": name}, "spec": spec}
    return [
        resource("PersistentVolumeClaim", "dr-test-data-restored",
                 {"accessModes": ["ReadWriteOnce"], "storageClassName": "local-path",
                  "resources": {"requests": {"storage": "1Gi"}}}),
        resource("Deployment", "dr-test-app", {
            "replicas": 1, "strategy": {"type": "Recreate"},
            "selector": {"matchLabels": {"app": "dr-test-app"}},
            "template": {"metadata": {"labels": {"app": "dr-test-app"}, "creationTimestamp": None},
                         "spec": {"nodeSelector": {"kubernetes.io/hostname": "k3s-worker-1"},
                                  "containers": [{"name": "app", "image": "example@sha256:abc",
                                                  "resources": {"limits": {"memory": "256Mi", "cpu": "500m"}},
                                                  "env": [{"name": "PORT", "value": "8080"}, {"name": "DB_PATH", "value": "/data/records.sqlite3"}],
                                                  "readinessProbe": {"httpGet": {"path": "/healthz", "port": "http"}}}],
                                  "volumes": [{"name": "data", "persistentVolumeClaim": {"claimName": "dr-test-data-restored"}}]}}}),
        resource("Service", "dr-test-app", {"type": "NodePort", "selector": {"app": "dr-test-app"},
                  "ports": [{"name": "http", "port": 8080, "targetPort": "http", "nodePort": 30080}]}),
    ]


class ConfigurationTest(unittest.TestCase):
    # Create independent desired and actual snapshots for each test.
    def setUp(self):
        self.expected = fixture()
        self.actual = copy.deepcopy(self.expected)

    # Return the differences reported by the configuration checker.
    def differences(self):
        return check.evaluate(self.expected, self.actual)[1]

    # Allow harmless API defaults and generated metadata.
    def test_defaults_and_generated_metadata_do_not_fail(self):
        self.actual[2]["spec"]["clusterIP"] = "10.43.0.8"
        self.actual[0]["spec"]["volumeName"] = "pvc-new-uid"
        self.actual[1]["status"] = {"readyReplicas": 1}
        del self.actual[1]["spec"]["template"]["metadata"]["creationTimestamp"]
        self.assertEqual(self.differences(), [])

    # Detect selector changes that could affect routing or scheduling.
    def test_changed_and_extra_selectors_fail(self):
        self.actual[2]["spec"]["selector"]["app"] = "wrong"
        self.assertTrue(self.differences())
        self.actual = copy.deepcopy(self.expected)
        self.actual[2]["spec"]["selector"]["extra"] = "unmatched"
        self.assertTrue(self.differences())

    # Detect changes to the image, storage, probes and resource limits.
    def test_wrong_image_storage_probe_and_limits_fail(self):
        for field in ("image", "storage", "probe", "limits"):
            with self.subTest(field=field):
                self.actual = copy.deepcopy(self.expected)
                pod = self.actual[1]["spec"]["template"]["spec"]
                if field == "image":
                    pod["containers"][0]["image"] = "wrong"
                elif field == "storage":
                    pod["volumes"][0]["persistentVolumeClaim"]["claimName"] = "wrong"
                elif field == "probe":
                    pod["containers"][0]["readinessProbe"]["httpGet"]["path"] = "/wrong"
                else:
                    pod["containers"][0]["resources"]["limits"]["memory"] = "128Mi"
                self.assertTrue(self.differences())

    # Report a missing expected Kubernetes resource.
    def test_missing_resource_fails(self):
        self.actual.pop(1)
        self.assertTrue(self.differences())

    # Allow reordered named entries but reject additional ones.
    def test_named_lists_allow_order_changes_not_extra_entries(self):
        env = self.actual[1]["spec"]["template"]["spec"]["containers"][0]["env"]
        env.reverse()
        self.assertEqual(self.differences(), [])
        env.append({"name": "UNEXPECTED", "value": "1"})
        self.assertTrue(self.differences())

    # Different unit notation can still describe the same resource amount.
    def test_equivalent_resource_quantities(self):
        self.actual[0]["spec"]["resources"]["requests"]["storage"] = "1073741824"
        limits = self.actual[1]["spec"]["template"]["spec"]["containers"][0]["resources"]["limits"]
        limits.update(cpu="0.5", memory="268435456")
        self.assertEqual(self.differences(), [])

    # Accept both supported Kubernetes JSON formats.
    def test_json_list_and_consecutive_documents(self):
        joined = "\n".join(json.dumps(item) for item in self.expected)
        self.assertEqual(check.objects(joined), self.expected)
        self.assertEqual(check.objects(json.dumps({"kind": "List", "items": self.expected})), self.expected)

    # Reject incomplete or ambiguous expected configurations.
    def test_empty_or_duplicate_expected_resources_rejected(self):
        for items in ([], self.expected + [self.expected[0]]):
            with self.assertRaises(ValueError):
                check.evaluate(items, self.actual)

    # Check saved results and refusal to overwrite evidence.
    def test_cli_records_result_and_protects_existing_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            (folder / "expected.json").write_text(json.dumps({"kind": "List", "items": self.expected}))
            (folder / "actual.json").write_text(json.dumps({"kind": "List", "items": self.actual}))
            command = [sys.executable, str(Path(check.__file__)), "--expected", str(folder / "expected.json"),
                       "--actual", str(folder / "actual.json"), "--revision", "a" * 40, "--output", str(folder / "result.json")]
            self.assertEqual(subprocess.run(command, capture_output=True).returncode, 0)
            original = (folder / "result.json").read_bytes()
            self.assertTrue(json.loads(original)["configuration_matches"])
            self.assertNotEqual(subprocess.run(command, capture_output=True).returncode, 0)
            self.assertEqual((folder / "result.json").read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
