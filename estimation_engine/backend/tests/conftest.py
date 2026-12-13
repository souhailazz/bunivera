import os

# Generic fixture identities; production deployments configure their own markers.
os.environ.setdefault("CUSTOMER_IDENTITY_MARKERS", "example customer,customer.example,example contact")
