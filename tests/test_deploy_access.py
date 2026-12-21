import json
import subprocess

import pytest

from scripts import deploy_access


GROUP = "sg-1234567890abcdef0"


@pytest.fixture
def access(monkeypatch):
    monkeypatch.setattr(deploy_access.time, "sleep", lambda seconds: None)
    return deploy_access.Access(GROUP, "123", "45", "2")


def rule(name, description, **changes):
    return {
        "GroupId": GROUP, "SecurityGroupRuleId": name, "Description": description,
        "IpProtocol": "tcp", "FromPort": 22, "ToPort": 22, "IsEgress": False, "CidrIpv4": "1.2.3.4/32",
        **changes,
    }


def test_access_lifecycle(monkeypatch, access):
    old = "harn-deploy:123:45:1"
    unrelated = [
        rule("permanent", "office"), rule("other-repo", "harn-deploy:456:45:1"),
        rule("egress", old, IsEgress=True), rule("other-group", old, GroupId="sg-12345678"),
        rule("range", old, CidrIpv4="1.2.3.0/24"), rule("other-port", old, FromPort=80, ToPort=80),
        rule("udp", old, IpProtocol="udp"), rule("unknown", old + "-manual"),
    ]
    rules = [*unrelated, rule("stale", old)]

    def respond(command, text):
        assert text
        if command[0] == "curl":
            return "1.2.3.4\n"
        assert command[:2] == ["aws", "ec2"]
        operation = command[2]
        if operation == "describe-security-group-rules":
            assert command[-1] == f"Name=group-id,Values={GROUP}"
            return json.dumps({"SecurityGroupRules": rules})
        assert command[command.index("--group-id") + 1] == GROUP
        if operation == "authorize-security-group-ingress":
            assert rules == unrelated
            assert json.loads(command[-1]) == [{
                "IpProtocol": "tcp", "FromPort": 22, "ToPort": 22,
                "IpRanges": [{"CidrIp": "1.2.3.4/32", "Description": "harn-deploy:123:45:2"}],
            }]
            rules.append(rule("current", access.description))
            return json.dumps({"SecurityGroupRules": [rules[-1]]})
        assert operation == "revoke-security-group-ingress"
        assert command[-2] == "--security-group-rule-ids"
        rules.remove(next(r for r in rules if r["SecurityGroupRuleId"] == command[-1]))
        return '{"Return": true}'

    monkeypatch.setattr(subprocess, "check_output", respond)
    access.open()
    assert rules[-1]["SecurityGroupRuleId"] == "current"
    later = rule("later", "harn-deploy:123:46:1")
    rules.append(later)
    # A new runner can recover the exact attempt, even if authorization lost its response.
    deploy_access.Access(GROUP, "123", "45", "2").close()
    access.close()
    assert rules == [*unrelated, later]


@pytest.mark.parametrize("value", ["0.0.0.0/0", "127.0.0.1", "192.168.1.1", "::1", "1.2.3.4\n5.6.7.8"])
def test_bad_runner_address_fails_before_aws(monkeypatch, access, value):
    monkeypatch.setattr(subprocess, "check_output", lambda *args, **kwargs: value)
    monkeypatch.setattr(deploy_access, "ec2", lambda *args: pytest.fail("Unexpected EC2 request"))
    with pytest.raises(ValueError):
        access.open()


def test_unconfirmed_cleanup_is_an_error(monkeypatch, access):
    monkeypatch.setattr(deploy_access, "ec2", lambda *args: {
        "SecurityGroupRules": [rule("stuck", access.description)]
    })
    with pytest.raises(RuntimeError, match="still present"):
        access.close()
