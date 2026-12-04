# -*- coding: utf-8 -*-
# Entry point: python -m dxs500service <config.json>
import sys

from dxs500service import service

sys.exit(service.main(sys.argv[1:]))
