"""Prevent regressions of the PyYAML sexagesimal integer CPU DoS."""

import sys
import unittest
from unittest.mock import patch

import yaml

from tools.ci.ci_yaml import UniqueKeyLoader


class YamlIntegerLimitTests(unittest.TestCase):
    """Exercise both Python and libyaml-backed safe constructors."""

    def test_long_sexagesimal_integers_are_rejected(self):
        """Reject excessive base-60 components before quadratic conversion."""
        loaders = [yaml.SafeLoader, yaml.FullLoader, UniqueKeyLoader]
        for name in ("CSafeLoader", "CFullLoader"):
            if hasattr(yaml, name):
                loaders.append(getattr(yaml, name))
        # A small deterministic bound avoids spending CPU even on vulnerable
        # versions. The upstream fix uses half the decimal digit limit.
        with patch.object(sys, "get_int_max_str_digits", return_value=640):
            for loader in loaders:
                with self.subTest(loader=loader.__name__):
                    with self.assertRaises(yaml.constructor.ConstructorError):
                        yaml.load("value: " + ":".join(["1"] * 321), Loader=loader)
                    self.assertEqual(
                        yaml.load("value: 1:02:03", Loader=loader),
                        {"value": 3723},
                    )


if __name__ == "__main__":
    unittest.main()
