"""Default customer entrypoint; legacy listener modules remain in Git/source.

No inbound HTTP or OpenClaw composition is imported by this customer path.
"""
from mycobrain_agent.customer_bridge.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
