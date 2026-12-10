"""Provide the ``sysdoctor`` console entry point."""

import sysdoctor.dashboard as dashboard_api

INTERRUPTED_EXIT_STATUS = 130


def main() -> int:
    """Run the dashboard, mapping a keyboard interrupt to the shell convention.

    Returns
    -------
    int
        The dashboard's exit status, or 130 when interrupted (as under
        ``watch``), so an operator's Ctrl-C ends quietly without a traceback.

    Examples
    --------
    ``sysdoctor`` runs this function as its console script.
    """
    try:
        return dashboard_api.main()
    except KeyboardInterrupt:
        return INTERRUPTED_EXIT_STATUS
