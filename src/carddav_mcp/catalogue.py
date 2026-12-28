"""The tools this server can offer, declared rather than discovered.

The filter has to answer "is this a name you have?" before anything is registered, and in read-only mode the write tools
never are. A catalogue derived from the registered tools would call `delete_contact` unknown there, which is wrong: it
exists and read-only suppresses it.
"""

READ_TOOLS = (
    "export_contacts",
    "get_contact",
    "get_contact_photo",
    "get_group",
    "get_server_info",
    "list_address_books",
    "list_changes",
    "list_contacts",
    "list_groups",
    "search_contacts",
    "upcoming_dates",
)

WRITE_TOOLS = (
    "create_contact",
    "create_group",
    "delete_contact",
    "delete_group",
    "move_contact",
    "update_contact",
    "update_group",
)

ALL_TOOLS = READ_TOOLS + WRITE_TOOLS

# What CARDDAV_ALLOW_TOOLS=essential selects: find a person, read them, add one, correct one. Left out on purpose:
# everything irreversible, the groups, the tools that return payloads, and the diagnostics.
ESSENTIAL_TOOLS = (
    "list_address_books",
    "list_contacts",
    "get_contact",
    "search_contacts",
    "create_contact",
    "update_contact",
)
