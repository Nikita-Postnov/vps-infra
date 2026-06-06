#!/bin/bash
/usr/bin/python3 -c "
import sys
sys.path.insert(0, '/root/telegram_bot')
import geocode_cache
from datetime import datetime
n = geocode_cache.purge_expired()
print(f'{datetime.now().isoformat()}: purged {n} entries')
"
