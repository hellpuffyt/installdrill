"""Runs the tests: `python tests`. On Linux this first enters the namespace that a drill needs."""

import sys

import pytest

from installdrill.wall import enter_namespace

enter_namespace(["tests", *sys.argv[1:]])
sys.exit(pytest.main(sys.argv[1:]))
