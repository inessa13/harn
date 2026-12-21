"""Manage temporary SSH access in the dedicated deployment security group."""

import argparse
from ipaddress import IPv4Address, IPv4Network
import json
import os
import re
import subprocess
import time


def ec2(operation, *args):
    output = subprocess.check_output([
        "aws", "ec2", operation, "--output", "json", "--no-cli-pager", *args,
    ], text=True)
    return json.loads(output)


class Access:
    def __init__(self, group, repository, run, attempt):
        if not re.fullmatch(r"sg-(?:[0-9a-f]{8}|[0-9a-f]{17})", group):
            raise ValueError("Expected a dedicated AWS_SECURITY_GROUP_ID.")
        if not all(re.fullmatch("[0-9]+", value) for value in (repository, run, attempt)):
            raise ValueError("Invalid Actions run identity.")
        self.group = group
        self.prefix = f"harn-deploy:{repository}:"
        self.description = f"{self.prefix}{run}:{attempt}"

    def rules(self, previous=False):
        response = ec2("describe-security-group-rules", "--filters", f"Name=group-id,Values={self.group}")
        for rule in response["SecurityGroupRules"]:
            description = rule.get("Description", "")
            if not re.fullmatch(self.prefix + r"[0-9]+:[0-9]+", description):
                continue
            if not previous and description != self.description:
                continue
            if (rule["GroupId"] == self.group and not rule["IsEgress"] and rule["IpProtocol"] == "tcp"
                    and rule["FromPort"] == rule["ToPort"] == 22 and "CidrIpv4" in rule
                    and IPv4Network(rule["CidrIpv4"]).prefixlen == 32):
                yield rule["SecurityGroupRuleId"]

    def close(self, previous=False):
        for rule_id in self.rules(previous):
            print(f"Revoking temporary SSH rule {rule_id}", flush=True)
            ec2("revoke-security-group-ingress", "--group-id", self.group, "--security-group-rule-ids", rule_id)
        for delay in (1, 2, 4):
            if not any(self.rules(previous)):
                print("Verified removal of temporary SSH access.")
                return
            time.sleep(delay)
        raise RuntimeError("Temporary SSH access is still present. Check the deployment security group.")

    def open(self):
        address = IPv4Address(subprocess.check_output([
            "curl", "-4fsS", "--max-time", "10", "--retry", "2", "https://checkip.amazonaws.com",
        ], text=True).strip())
        if not address.is_global or address.is_multicast:
            raise ValueError("Expected a public runner IPv4 address.")
        # The harn-staging concurrency group allows only one deployment at a time.
        self.close(previous=True)
        permission = {
            "IpProtocol": "tcp", "FromPort": 22, "ToPort": 22,
            "IpRanges": [{"CidrIp": f"{address}/32", "Description": self.description}],
        }
        response = ec2("authorize-security-group-ingress", "--group-id", self.group,
                       "--ip-permissions", json.dumps([permission]))
        rule_id = response["SecurityGroupRules"][0]["SecurityGroupRuleId"]
        print(f"Created temporary SSH rule {rule_id} for {self.description}", flush=True)
        for delay in (1, 2, 4):
            time.sleep(delay)
            if rule_id in self.rules():
                return
        raise RuntimeError("Temporary SSH rule was not visible after creation.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["open", "close"])
    parser.add_argument("run")
    parser.add_argument("attempt")
    args = parser.parse_args()
    access = Access(os.environ["AWS_SECURITY_GROUP_ID"], os.environ["GITHUB_REPOSITORY_ID"],
                    args.run, args.attempt)
    if args.action == "open":
        access.open()
    else:
        access.close()
