"""Run the buildlimits collector as ``python -m sysdoctor.buildlimits_cli``.

The dashboard starts the collector through this module, so the collector
module itself stays within the repository's module-length limit.
"""

from sysdoctor.buildlimits_collect import main

if __name__ == "__main__":
    raise SystemExit(main())
