"""Unit tests for the monitoring scripts. They need neither a cluster nor MySQL:
kubectl, curl and the database driver are replaced by fakes."""

import importlib.util
import os
import subprocess
import sys
import types
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "monitoring" / "scripts"

os.environ.update(DB_PASSWORD="test", NODE_IP="10.0.0.5")
calls = []


class FakeCursor:
    def __init__(self):
        self.queries = []

    def execute(self, query, params=None):
        self.queries.append(" ".join(query.split()))

    def fetchall(self):
        if "FROM namespaces_cpu" in self.queries[-1]:
            return [("team-a", 150.0, 100.0), ("team-b", 20.0, 100.0)]
        return []

    def close(self):
        pass


class FakeConnection:
    def cursor(self):
        return FakeCursor()

    def commit(self):
        pass

    def close(self):
        pass


def fake_connect(**_kwargs):
    return FakeConnection()


connector = types.ModuleType("mysql.connector")
connector.connect = fake_connect
mysql_module = types.ModuleType("mysql")
mysql_module.connector = connector
sys.modules["mysql"] = mysql_module
sys.modules["mysql.connector"] = connector


class Result:
    def __init__(self, stdout="", returncode=0):
        self.stdout = stdout
        self.stderr = ""
        self.returncode = returncode


def fake_run(command, **kwargs):
    calls.append(command)
    assert isinstance(command, list), "commands must be lists (no shell)"
    assert "shell" not in kwargs
    if command[:3] == ["kubectl", "get", "pod"]:
        return Result("docker://abc123def")
    return Result("ok")


subprocess.run = fake_run


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_enforcer():
    check = load("check_cpu_namespace")
    check.check_cpu_time_usage()
    kubectl_calls = [call for call in calls if call[0] == "kubectl"]
    assert kubectl_calls == [
        ["kubectl", "apply", "-f", "/scripts/pod-quota-to-zero.yaml", "-n", "team-a"],
        ["kubectl", "delete", "pods", "--all", "-n", "team-a"],
    ], kubectl_calls
    joined = " ".join(" ".join(call) for call in calls)
    assert "--token" not in joined and "--insecure-skip-tls-verify" not in joined
    print("PASS enforcer acts only on the namespace over its quota")


def test_pod_id():
    monitor = load("monitor_pods_cpu")
    assert monitor.get_pod_id("team-a", "nginx1") == "abc123def"
    subprocess.run = lambda command, **kwargs: Result("containerd://zzz999")
    assert monitor.get_pod_id("team-a", "nginx1") == "zzz999"
    subprocess.run = lambda command, **kwargs: Result("")
    assert monitor.get_pod_id("team-a", "pending") is None
    subprocess.run = fake_run
    print("PASS get_pod_id supports docker://, containerd:// and pods without containers")


def test_metrics_and_curl():
    monitor = load("monitor_pods_cpu")
    sample = (
        'pod_cpu_usage_seconds_total{namespace="team-a",pod="nginx1"} 12.5\n'
        'pod_cpu_usage_seconds_total{namespace="kube-system",pod="coredns"} 99.1\n'
    )
    records = monitor.parse_metrics(sample)
    assert records[0] == {"namespace": "team-a", "pod": "nginx1", "cpu_usage_seconds": 12.5}
    assert monitor.METRICS_URL == "https://10.0.0.5:10250/metrics/resource"

    seen = []

    def recording_run(command, **kwargs):
        seen.append(command)
        return Result("metrics")

    subprocess.run = recording_run
    monitor.KUBELET_CA = None
    monitor.get_kubernetes_metrics("TOKEN")
    assert "-k" in seen[-1] and "--cacert" not in seen[-1]
    monitor.KUBELET_CA = "/ca.crt"
    monitor.get_kubernetes_metrics("TOKEN")
    assert "--cacert" in seen[-1] and "-k" not in seen[-1]
    subprocess.run = fake_run
    print("PASS metrics parsing and TLS options")


def test_system_namespaces_ignored():
    monitor = load("monitor_pods_cpu")
    calls.clear()
    records = [
        {"namespace": "team-a", "pod": "nginx1", "cpu_usage_seconds": 1.0},
        {"namespace": "kube-system", "pod": "coredns", "cpu_usage_seconds": 2.0},
    ]
    monitor.store_data_in_db(records)
    pod_lookups = [call for call in calls if call[:3] == ["kubectl", "get", "pod"]]
    assert len(pod_lookups) == 1 and pod_lookups[0][3] == "nginx1"
    print("PASS system namespaces are not accounted")


if __name__ == "__main__":
    test_enforcer()
    test_pod_id()
    test_metrics_and_curl()
    test_system_namespaces_ignored()
