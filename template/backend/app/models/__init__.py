"""The shapes the contract is made of, one module each. Change one and run `make openapi`.

Import a shape from the module that defines it: `from app.models.tasks import Task`. This package
imports nothing. The modules are layered: `shared` imports nothing, and `LAYERS` in
`tests/models/layers.py` says what each other module may import. `docs/adr/template/0007`.
"""
