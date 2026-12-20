"""Inventory rules, OS support matrix, thresholds, port matrix and secret handling."""
from splunk_deployer import topology
from splunk_deployer.models import Credentials, Host, Project, Role
from splunk_deployer.vault import Masker, Vault


def project(**over) -> Project:
    hosts = [
        Host(id="a", address="10.0.0.1", roles=[Role.indexer]),
        Host(id="b", address="10.0.0.2", roles=[Role.indexer]),
        Host(id="c", address="10.0.0.3", roles=[Role.cluster_manager, Role.license_manager]),
        Host(id="d", address="10.0.0.4", roles=[Role.search_head]),
        Host(id="e", address="10.0.0.5", roles=[Role.heavy_forwarder]),
    ]
    base = dict(
        id="p", name="t", hosts=hosts, admin_password="long-enough", package_path="/tmp/splunk.tgz",
        license_file="/tmp/x.lic", cluster={"secret": "s3cret-key"}, creds={"ssh_user": "ops", "password": "pw-123456"},
    )
    base.update(over)
    return Project.model_validate(base)


def errors(p: Project) -> str:
    return " | ".join(i["message"] for i in topology.validate(p) if i["level"] == "error")


def test_valid_inventory_has_no_errors():
    assert errors(project()) == ""


def test_inventory_rules():
    p = project()
    p.hosts = p.hosts[1:]
    assert "at least 2 indexers" in errors(p)
    p = project()
    p.hosts[3].roles.append(Role.cluster_manager)
    assert "Exactly one cluster manager" in errors(p) and "must be separate" in errors(p)
    p = project()
    p.hosts[0].roles.append(Role.license_manager)
    assert "must not hold any other role" in errors(p)
    p = project()
    p.hosts[1].address = "10.0.0.1"
    assert "more than once" in errors(p)
    assert "search factor cannot be higher" in errors(project(cluster={"secret": "x", "search_factor": 3}))
    assert "at least 8 characters" in errors(project(admin_password="short"))
    assert "SSH password" in errors(project(creds={"ssh_user": "ops"}))


def test_logins_per_server():
    own = {"ssh_user": "idxadmin", "password": "own-pw-123"}
    p = project()
    p.hosts[0].creds = Credentials(**own)
    assert errors(p) == ""
    assert p.creds_for(p.hosts[0]).ssh_user == "idxadmin" and p.creds_for(p.hosts[1]).ssh_user == "ops"
    assert "own-pw-123" in p.secrets()

    # A server's own login is checked on its own, and the message names the server.
    p.hosts[0].creds = Credentials(ssh_user="idxadmin")
    assert "10.0.0.1, own login: enter the SSH password" in errors(p)
    p.hosts[0].creds = Credentials(ssh_user="idxadmin", auth="key")
    assert "10.0.0.1, own login: enter the path to the SSH private key" in errors(p)

    # The shared login is not needed when every server has its own.
    p = project(creds={})
    assert "SSH user name" in errors(p)
    for h in p.hosts:
        h.creds = Credentials(**own)
    assert errors(p) == ""


def test_os_support_matrix():
    assert topology.os_support("ol", "9.5") == "supported"
    assert topology.os_support("rhel", "10.0") == "supported"
    assert topology.os_support("ol", "10.0") == "unlisted"   # Oracle Linux 10 is not on Splunk's 10.0 list
    assert topology.os_support("ubuntu", "24.04") == "supported"
    assert topology.os_support("ubuntu", "20.04") == "deprecated"
    assert topology.os_support("centos", "7") == "unlisted"


def test_thresholds_take_the_largest_role():
    p = project()
    assert topology.required(p, p.hosts[0]).cpus == 24
    assert topology.required(p, p.hosts[3]).disk_gb == 300
    p.profile = "lab"
    assert topology.required(p, p.hosts[3]).cpus == 2


def test_port_matrix():
    p = project()
    paths = {(s.id, d.id, port) for s, d, port, _ in topology.port_matrix(p)}
    assert ("a", "b", 9887) in paths and ("b", "a", 9887) in paths     # replication both ways
    assert ("e", "a", 9997) in paths                                     # heavy forwarder to indexer
    assert ("d", "c", 8089) in paths and ("d", "a", 8089) in paths       # search head to manager and peers
    assert ("a", "c", 8089) in paths                                     # peer to manager, and licence
    assert not any(s == d for s, d, _ in paths)


def test_vault_and_masker(tmp_path):
    v = Vault(tmp_path)
    token = v.encrypt("hunter2-secret")
    assert token.startswith("enc:") and "hunter2" not in token
    assert v.decrypt(token) == "hunter2-secret" and v.encrypt("") == ""
    assert Vault(tmp_path).decrypt(token) == "hunter2-secret"   # key survives a restart
    mask = Masker(["p@ss word'1", "", "abc"])
    assert mask("login -auth admin:p@ss word'1 done") == "login -auth admin:**** done"
    import shlex

    assert "word" not in mask("splunk login -auth " + shlex.quote("p@ss word'1"))   # shell-quoted form is masked too
    assert mask("abc stays") == "abc stays"                                          # too short to mask safely
