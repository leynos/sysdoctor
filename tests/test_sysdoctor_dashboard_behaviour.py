"""Run the dashboard scenarios; their steps are shared in ``tests/steps/``."""

from pytest_bdd import scenarios

pytest_plugins = ["steps.command_steps"]

scenarios("features/dashboard.feature")
