
import json
def log_event(event, data):
	print(json.dumps({"event": event, **data}))
