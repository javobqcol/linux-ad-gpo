# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for AD LDIF parsing, nested OU extraction, and recursive groups."""

from __future__ import annotations

import base64
import unittest

from server.api.ad_directory import ADDirectory, extract_ancestor_ous, parse_ldif


class TestADDirectory(unittest.TestCase):
    def test_parse_ldif_folding_and_base64(self) -> None:
        utf8_desc = base64.b64encode("Dirección Técnica".encode("utf-8")).decode("ascii")
        sample = (
            "# comment\n"
            "dn: OU=Tech,\n"
            " DC=ad,DC=example,DC=internal\n"
            "ou: Tech\n"
            f"description:: {utf8_desc}\n"
            "\n"
        )
        recs = parse_ldif(sample)
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["dn"][0], "OU=Tech,DC=ad,DC=example,DC=internal")
        self.assertEqual(recs[0]["description"][0], "Dirección Técnica")

    def test_extract_ancestor_ous_root_to_leaf(self) -> None:
        base = "DC=ad,DC=example,DC=internal"
        dn = "CN=PC-05,OU=RoomA,OU=Building1,OU=Workstations,DC=ad,DC=example,DC=internal"
        self.assertEqual(
            extract_ancestor_ous(dn, base),
            [
                "ou=workstations",
                "ou=building1,ou=workstations",
                "ou=rooma,ou=building1,ou=workstations",
            ],
        )
        self.assertEqual(extract_ancestor_ous(f"CN=alice,CN=Users,{base}", base), [])

    def test_resolve_user_with_recursive_cyclic_groups(self) -> None:
        base = "DC=ad,DC=example,DC=internal"

        def fake_ldb(args: list[str]) -> str:
            joined = " ".join(args)
            if "defaultNamingContext" in args:
                return f"dn:\ndefaultNamingContext: {base}\n\n"
            if "(sAMAccountName=alice)" in joined:
                return (
                    f"dn: CN=Alice,OU=Dev,OU=Staff,{base}\n"
                    "sAMAccountName: alice\n"
                    f"memberOf: CN=TeamA,OU=Groups,{base}\n\n"
                )
            if f"CN=TeamA,OU=Groups,{base}" in args:
                return (
                    f"dn: CN=TeamA,OU=Groups,{base}\n"
                    "sAMAccountName: TeamA\n"
                    f"memberOf: CN=Engineering,OU=Groups,{base}\n\n"
                )
            if f"CN=Engineering,OU=Groups,{base}" in args:
                # Introduce a cycle back to TeamA to verify cycle safety
                return (
                    f"dn: CN=Engineering,OU=Groups,{base}\n"
                    "sAMAccountName: Engineering\n"
                    f"memberOf: CN=TeamA,OU=Groups,{base}\n\n"
                )
            return ""

        ad = ADDirectory(domain="ad.example.internal", runner=fake_ldb)
        user = ad.resolve_user("EXAMPLE\\alice")
        self.assertEqual(user.name, "alice")
        self.assertEqual(user.ancestor_ous, ["ou=staff", "ou=dev,ou=staff"])
        self.assertEqual(user.groups, {"teama", "engineering"})

    def test_resolve_computer_enabled_and_disabled_flags(self) -> None:
        base = "DC=ad,DC=example,DC=internal"

        def fake_ldb(args: list[str]) -> str:
            joined = " ".join(args).lower()
            if "defaultnamingcontext" in joined:
                return f"dn:\ndefaultNamingContext: {base}\n\n"
            if "wkst-ok$" in joined:
                return f"dn: CN=WKST-OK,OU=Workstations,{base}\ncn: WKST-OK\nuserAccountControl: 4096\n\n"
            if "wkst-bad$" in joined:
                return f"dn: CN=WKST-BAD,OU=Workstations,{base}\ncn: WKST-BAD\nuserAccountControl: 4098\n\n"
            return ""

        ad = ADDirectory(domain="ad.example.internal", runner=fake_ldb)
        self.assertTrue(ad.resolve_computer("WKST-OK").enabled)
        self.assertFalse(ad.resolve_computer("WKST-BAD").enabled)


if __name__ == "__main__":
    unittest.main()
