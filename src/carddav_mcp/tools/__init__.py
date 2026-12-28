"""The tools, in the order clients see them."""

from carddav_mcp.tools.books import get_server_info, list_address_books
from carddav_mcp.tools.common import Tool
from carddav_mcp.tools.contacts import (
    export_contacts,
    get_contact,
    get_contact_photo,
    list_changes,
    list_contacts,
    search_contacts,
)
from carddav_mcp.tools.contacts_write import create_contact, delete_contact, move_contact, update_contact
from carddav_mcp.tools.dates import upcoming_dates
from carddav_mcp.tools.groups import get_group, list_groups
from carddav_mcp.tools.groups_write import create_group, delete_group, update_group

TOOLS: tuple[Tool, ...] = (
    list_address_books,
    get_server_info,
    list_contacts,
    get_contact,
    search_contacts,
    get_contact_photo,
    export_contacts,
    list_changes,
    upcoming_dates,
    list_groups,
    get_group,
    create_contact,
    update_contact,
    delete_contact,
    move_contact,
    create_group,
    update_group,
    delete_group,
)
