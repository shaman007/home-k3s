"""Prevent regressions of the PyYAML sexagesimal integer CPU DoS."""

import sys
import unittest
from unittest.mock import patch

import yaml

from tools.ci.ci_yaml import UniqueKeyLoader


def load_fixture(loader, text):
    """Exercise each constructor directly and release native parser resources."""
    parser = loader(text)
    try:
        return parser.get_single_data()
    finally:
        parser.dispose()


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
                        load_fixture(loader, "value: " + ":".join(["1"] * 321))
                    self.assertEqual(
                        load_fixture(loader, "value: 1:02:03"),
                        {"value": 3723},
                    )


if __name__ == "__main__":
    unittest.main()
