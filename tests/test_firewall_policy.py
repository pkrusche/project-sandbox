import ipaddress
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from project_sandbox import cli, firewall, firewall_init

IP = ipaddress.ip_address


class FirewallPolicyTests(TestCase):
    def test_provider_defaults_and_combinable_opt_ins(self):
        parser = cli.build_parser()
        for agent, domains in (
            ("claude", firewall.ANTHROPIC_HOSTS),
            ("codex", firewall.OPENAI_HOSTS),
            ("copilot", firewall.GITHUB_HOSTS),
            ("agy", firewall.ANTIGRAVITY_HOSTS),
            ("opencode", ()),
            ("pi", ()),
            ("bash", ()),
        ):
            with self.subTest(agent=agent):
                args = parser.parse_args(["--agent", agent, "/workspace", "debian"])
                policy = cli._public_firewall_destinations(args, agent, None)
                self.assertEqual(
                    {(d.hostname, d.port) for d in policy},
                    {(host, 443) for host in domains},
                )
        args = parser.parse_args(
            [
                "--allow-openai",
                "--allow-anthropic",
                "--allow-github",
                "--extra-domain",
                "extra.example",
                "--allow-destination",
                "registry.example:8443",
                "/workspace",
                "debian",
            ]
        )
        destinations = {
            (d.hostname, d.port)
            for d in cli._public_firewall_destinations(args, "bash", None)
        }
        for host in (
            "api.openai.com",
            "api.anthropic.com",
            "github.com",
            "extra.example",
        ):
            self.assertIn((host, 443), destinations)
        self.assertIn(("registry.example", 8443), destinations)
        self.assertNotIn(("registry.example", 443), destinations)

    def test_public_literal_validation(self):
        for value in (
            "127.0.0.1:443",
            "[::ffff:10.0.0.1]:443",
            "host:0",
            "host:65536",
            "host:abc",
            "host",
            "2001:4860::8888:443",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                firewall.parse_public_destination(value)
        self.assertEqual(
            firewall.parse_public_destination("[2001:4860::8888]:8443"),
            firewall_init.Destination("2001:4860::8888", 8443),
        )

    def test_dns_answers_are_filtered_independently(self):
        public = ("8.8.8.8", "2606:4700::1111", "64:ff9b::808:808")
        excluded = (
            "127.0.0.1",
            "10.0.0.1",
            "100.64.0.1",
            "192.0.2.1",
            "224.0.0.1",
            "::1",
            "fc00::1",
            "fe80::1",
            "ff02::1",
            "2001:db8::1",
            "3fff::1",
            "::ffff:10.0.0.5",
            "2002:a00:5::",
            "2001:0:808:808:0:0:f5ff:fffa",
            "64:ff9b::a00:5",
            "64:ff9b:1::808:808",
        )
        with (
            patch.object(
                firewall_init,
                "dns_answers",
                return_value=[*public, *excluded, "::ffff:8.8.8.8"],
            ),
            patch("sys.stderr.write") as error,
        ):
            self.assertEqual(
                firewall_init.resolve_public("mixed.example", True),
                list(map(IP, public)),
            )
            self.assertEqual(
                firewall_init.resolve_public("mixed.example", False), [IP("8.8.8.8")]
            )
        for address in excluded:
            with self.subTest(address=address):
                self.assertIn(
                    address, " ".join(str(arg) for arg in error.call_args_list)
                )

    def test_rules_match_exact_ports_and_preserve_dedicated_endpoints(self):
        policy = firewall_init.Policy(
            1,
            "on",
            False,
            (
                firewall_init.Destination("https.example", 443),
                firewall_init.Destination("registry.example", 8443),
            ),
            (
                firewall_init.Endpoint(
                    "gateway", 4000, "Agent proxy", "http", "/v1", True
                ),
            ),
            (),
        )
        with (
            patch.object(firewall_init, "enable_ipv6", return_value=True),
            patch.object(
                firewall_init,
                "resolve_public",
                side_effect=[[IP("8.8.8.8")], [IP("2606:4700::1111")]],
            ),
            patch.object(
                firewall_init, "resolve_endpoint", return_value=[IP("10.0.0.2")]
            ),
            patch.object(firewall_init, "pin_hosts"),
            patch.object(firewall_init, "reset_tables"),
            patch.object(firewall_init, "command") as command,
        ):
            firewall_init.apply(policy)
        rules = [call.args for call in command.call_args_list]
        self.assertIn(("ipset", "-exist", "add", "allowed-ipv4", "8.8.8.8"), rules)
        for rule in rules:
            if "--match-set" in rule:
                self.assertEqual(rule[rule.index("--dport") + 1], "443")
                self.assertEqual(rule[rule.index("-p") + 1], "tcp")
        self.assertIn(
            (
                "ip6tables",
                "-A",
                "OUTPUT",
                "-d",
                "2606:4700::1111",
                "-p",
                "tcp",
                "--dport",
                "8443",
                "-j",
                "ACCEPT",
            ),
            rules,
        )
        self.assertIn(
            (
                "iptables",
                "-A",
                "OUTPUT",
                "-d",
                "10.0.0.2",
                "-p",
                "tcp",
                "--dport",
                "4000",
                "-j",
                "ACCEPT",
            ),
            rules,
        )

    def test_invalid_policy_stops_before_installing_rules(self):
        for data in (None, "{", '{"version": 2}', "[]"):
            with self.subTest(data=data), TemporaryDirectory() as tmp:
                directory = Path(tmp)
                if data is not None:
                    (directory / "policy.json").write_text(data)
                with (
                    patch.object(
                        firewall_init, "POLICY_PATH", directory / "policy.json"
                    ),
                    patch.object(firewall_init, "GUARD", directory / "guard"),
                    patch.object(firewall_init, "apply") as apply,
                    patch.object(firewall_init.os, "chdir"),
                    patch.object(firewall_init.os, "umask"),
                    patch.dict(firewall_init.os.environ),
                ):
                    self.assertEqual(firewall_init.main(), 1)
                apply.assert_not_called()
                self.assertTrue((directory / "guard").is_dir())

    def test_firewall_off_revokes_sudo_and_skips_rules(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            rule = directory / "sudo-rule"
            rule.touch()
            policy = firewall_init.Policy(
                1,
                "off",
                True,
                (),
                (
                    firewall_init.Endpoint(
                        "egress", 3128, "Internet proxy", "http", "", True
                    ),
                ),
                (4000,),
            )
            mount = firewall.session_mount(directory, policy)
            self.assertIn("target=/project-sandbox-firewall,readonly", mount)
            path = directory / "firewall/policy.json"
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            with (
                patch.object(firewall_init, "POLICY_PATH", path),
                patch.object(firewall_init, "GUARD", directory / "guard"),
                patch.object(firewall_init, "SUDO_RULE", rule),
                patch.object(firewall_init, "install_sidecar_cas"),
                patch.object(firewall_init, "apply") as apply,
                patch.object(firewall_init.os, "chdir"),
                patch.object(firewall_init.os, "umask"),
                patch.dict(firewall_init.os.environ),
            ):
                self.assertEqual(firewall_init.main(), 0)
                self.assertEqual(firewall_init.main(), 1)
            apply.assert_not_called()
            self.assertFalse(rule.exists())
