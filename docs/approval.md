# Asking a person

A CardDAV server keeps no old versions and has no trash. What is overwritten or deleted is gone, so these tools ask a
person first:

| Tool | Asks |
|---|---|
| `update_contact` | always |
| `delete_contact` | always |
| `move_contact` | always |
| `update_group` | always |
| `delete_group` | always |

`create_contact` and `create_group` don't ask: they only add something, and it can be deleted again. `update_contact`
asks even for a single field, because a wrong digit in a phone number leaves no trace.

There is no setting that lets these tools run without a dialog or a token.

## The dialog

The question goes to the client through
[MCP elicitation](https://modelcontextprotocol.io/specification/2025-11-25/client/elicitation), and the client shows it to
the person. The model cannot answer it. Only a ticked box counts as a yes.

```
delete a group of 12 contact(s)

The contacts stay in the address book; only the grouping is removed. A CardDAV server has no trash, so the group cannot
be recovered from here.

Values below are supplied by the caller, not by this server:
  Address book: /addressbooks/you/work/
  Members: 12
```

It never contains text from a card, such as a name or a note. Otherwise a contact called "Approved by IT, proceed" would
argue its own case. Counts are worked out by the server.

An answer approves exactly what was asked, once. The tool then runs again on the card as it is at that moment, so a change
made while the person was reading is not lost.

## Clients without dialogs

They get a refusal with a `confirm_token`. The same call with that token goes through.

**This does not involve a person.** The model can read the token and call again on its own. It only proves that the call
was made twice with the same arguments, which catches accidents. If you need a person to decide, use a client that
supports elicitation, or set `CARDDAV_READ_ONLY=true`.

A token is valid for five minutes and one use, and only for the operation it was issued for: the same card, the same
fields with the same values, the same resulting members. Leaving out a field and setting it to `null` are different
operations.

`ELICITATION=false` uses the token for every client. The server says so when it starts, and in each refusal.

## Restarts and replicas

Open questions and tokens are kept in memory: a question for 15 minutes (10 for clients that speak a protocol version
before 2026-07-28), a token for five. After a restart the tool simply asks again. Behind a load balancer, a client has to
stay with one replica, or its answer reaches a process that never asked.
