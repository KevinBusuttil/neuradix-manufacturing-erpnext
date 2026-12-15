"""HTTP routes an integration principal may use. Dependency-free for fast tests.

Every principal may send a plain GET to the read methods. A principal that also holds the
Operator role may additionally call the command methods, the posted-output read and the material
reads with their own HTTP method. The Poster role opens no further route: its Stock Entry and
batch rights are used only inside ``submit_command``. Nothing else is reachable.
"""

READ_METHODS = ("capabilities", "work_orders", "work_order", "work_order_deletions")
# Command method -> the only HTTP method it accepts (EN-02).
COMMAND_METHODS = {
    "submit_command": "POST",
    "fence_command": "POST",
    "command_outcome": "GET",
    "production_output": "GET",
    # Material reads (ADR-0012 M11, M12): Operator principals only, like the posted-output read.
    "stock_entries": "GET",
    "wip_stock": "GET",
}
METHOD_MODULE = "neuradix_manufacturing_erpnext.api.v1."
ROUTE_PREFIXES = ("/api/method/", "/api/v1/method/")
ALLOWED_PATHS = frozenset(
    prefix + METHOD_MODULE + method for prefix in ROUTE_PREFIXES for method in READ_METHODS
)
COMMAND_PATHS = {
    prefix + METHOD_MODULE + method: http
    for prefix in ROUTE_PREFIXES
    for method, http in COMMAND_METHODS.items()
}


def is_allowed_request(method, path, form_dict, operator=False):
    # Frappe dispatches a `cmd` form value before path routing, so it must be absent.
    if (form_dict or {}).get("cmd"):
        return False
    if path in ALLOWED_PATHS:
        return method == "GET"
    if operator and path in COMMAND_PATHS:
        return method == COMMAND_PATHS[path]
    return False
