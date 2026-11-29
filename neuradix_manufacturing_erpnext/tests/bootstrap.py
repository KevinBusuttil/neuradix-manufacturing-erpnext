"""Test-runner bootstrap.

``bench run-tests --app neuradix_manufacturing_erpnext`` runs only this app's ``before_tests``
hook. ERPNext v16 no longer ships a ``before_tests`` hook: its own suites bootstrap through
``erpnext.tests.utils``, which builds a large preset data set as an import side effect, so this
module neither imports nor relies on it. It reproduces the minimal set-up ERPNext's v15 hook
performed, on v16 APIs: complete the setup wizard once (time zone America/New_York, a fiscal year
for the current calendar year), give Administrator every role and set ERPNext's test defaults.
It only runs under the Frappe test runner on a disposable site.
"""

import frappe
from frappe.utils import now_datetime


def before_tests():
    from erpnext.setup.utils import _enable_all_roles_for_admin, set_defaults_for_tests
    from frappe.desk.page.setup_wizard.setup_wizard import setup_complete

    frappe.clear_cache()
    if not frappe.db.a_row_exists("Company"):
        year = now_datetime().year
        setup_complete(
            {
                "currency": "USD",
                "full_name": "Test User",
                "company_name": "Wind Power LLC",
                "timezone": "America/New_York",
                "company_abbr": "WP",
                "industry": "Manufacturing",
                "country": "United States",
                "fy_start_date": f"{year}-01-01",
                "fy_end_date": f"{year}-12-31",
                "language": "english",
                "company_tagline": "Testing",
                "email": "test@erpnext.com",
                "password": "test",
                "chart_of_accounts": "Standard",
            }
        )
    _enable_all_roles_for_admin()
    set_defaults_for_tests()
    frappe.db.commit()  # nosemgrep: the bootstrap must persist for the test classes that follow
