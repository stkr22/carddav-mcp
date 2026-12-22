import { z } from 'zod';
import type { McpServer } from '@modelcontextprotocol/server';

import { assess, sanitizeShortText } from '../analyze.js';
import { isOpaqueToken } from '../api.js';
import {
  SUMMARY_PROPS,
  syncCollectionBody,
  textOf,
  type VCardProp,
} from '../dav-xml.js';
import { ToolInputError } from '../errors.js';
import { buildFilter, fieldsOf, whereSchema } from '../filter.js';
import {
  boundedLimit,
  byName,
  getCards,
  listCards,
  listNames,
  resourceNameOf,
  searchCards,
  shapeEach,
} from '../entries.js';
import { buildEntityId, parseEntityId } from '../entity-id.js';
import {
  fullContact,
  notes,
  shapedContact,
  untrustedFields,
} from '../output-schema.js';
import {
  errorResult,
  exportResult,
  fencedUntrustedResult,
  MAX_RESULT_BYTES,
  ownWordsResult,
  pagedResult,
  run,
} from '../result.js';
import {
  fencedTextOf,
  freeTextOf,
  includeProps,
  shapeFull,
  shapeSummary,
} from '../shape.js';
import {
  addressBooksParam,
  addressBookRef,
  entityId,
  includeParam,
  limitParam,
  offsetParam,
  searchField,
} from '../schema.js';
import { MAX_MAX_ENTRIES } from '../config.js';
import { photoBytes, photoInfo } from '../vcard.js';
import { assertNotGroup } from '../groups.js';
import { READ_ONLY } from './annotations.js';
import {
  applyLimit,
  loadById,
  resolveBooks,
  type ToolContext,
} from './common.js';

/**
 * Ceiling on a photo `get_contact_photo` will hand over.
 *
 * Below the resource ceiling in `api.ts` on purpose: that one bounds what may
 * be read at all, this one bounds what is worth putting into a model's context
 * as base64. A contact photograph past this size is a scan of something rather
 * than a portrait.
 *
 * Base64 costs a third on top, so this is roughly 683 kB of context.
 */
const MAX_PHOTO_BYTES = 512 * 1024;

/** Cards per multiget in an export. */
const EXPORT_BATCH = 10;

function unreadableNote(unreadable: number): string {
  return (
    `${unreadable} card(s) could not be parsed and were left out. ` +
    'They are usually old exports from another client.'
  );
}

/**
 * The read tools for contacts.
 *
 * The split between `list_contacts` and `get_contact` is the same one the
 * sister server draws between a listing and a detail view, and here it is worth
 * more: a listing retrieves only `SUMMARY_PROPS`, so a hundred contacts cost a
 * few kilobytes instead of the several megabytes their inline photos would
 * come to. `write.ts` never accepts one of those entries.
 */
export function registerContactTools(
  server: McpServer,
  context: ToolContext
): void {
  server.registerTool(
    'list_contacts',
    {
      title: 'List contacts',
      description:
        'Contacts in one or more address books, as short summaries: name, ' +
        'organisation, title, email addresses, phone numbers, categories, ' +
        'birthday and anniversary. `include` adds urls, addresses or ' +
        'messaging handles. Only these properties are fetched, so this stays ' +
        'cheap on a large address book — get_contact returns the whole card, ' +
        'including whether it has a photo. Sorted by name; `offset` pages.',
      inputSchema: z.object({
        address_books: addressBooksParam,
        limit: limitParam,
        offset: offsetParam,
        include: includeParam,
        include_groups: z
          .boolean()
          .optional()
          .describe(
            'Include group cards in the listing. Off by default: a group is ' +
              'a vCard like any other, and mixing them into a contact list is ' +
              'usually not what was meant. list_groups reads them properly.'
          ),
      }),
      annotations: READ_ONLY,
      outputSchema: z.object({
        ...untrustedFields,
        contacts: z.array(shapedContact),
        count: z.number().int(),
        total: z
          .number()
          .int()
          .describe(
            'Contacts in these address books, before limit and offset.'
          ),
        address_books: z.array(z.string()),
        notes,
      }),
    },
    async (args) =>
      run(async () => {
        const { books } = await resolveBooks(context, args.address_books);
        const limit = boundedLimit(
          args.limit,
          context.config.maxEntries,
          MAX_MAX_ENTRIES
        );
        const documents = await listCards(context.api, books, [
          ...SUMMARY_PROPS,
          ...includeProps(args.include),
        ]);

        const collected: string[] = [];
        let groupsHidden = 0;
        const { shaped, unreadable } = shapeEach(
          documents,
          (card, document) => {
            const entry = shapeSummary(
              card,
              document.book,
              document.resourceName,
              args.include,
              books.length > 1
            );
            if (entry.is_group !== true || args.include_groups === true) {
              return entry;
            }
            groupsHidden += 1;
            return undefined;
          }
        );
        shaped.sort(byName);
        const offset = args.offset ?? 0;
        const { shown } = applyLimit(shaped, limit, offset);
        if (unreadable > 0) collected.push(unreadableNote(unreadable));
        // Counted rather than merely skipped, for the same reason
        // `list_address_books` counts what the allowlist withheld: an absence
        // nobody explained reads as a non-existence, and "there are no groups
        // in this book" is a different fact from "you did not ask for them".
        if (groupsHidden > 0) {
          collected.push(
            `${groupsHidden} group card(s) are in these address books and were ` +
              'left out. Pass include_groups to list them here, or use ' +
              'list_groups.'
          );
        }

        return pagedResult(
          {
            contacts: shown,
            total: shaped.length,
            address_books: books.map((book) => book.path),
            ...(collected.length > 0 ? { notes: collected } : {}),
          },
          { key: 'contacts', offset, total: shaped.length }
        );
      })
  );

  server.registerTool(
    'get_contact',
    {
      title: 'Read one contact in full',
      description:
        'The complete card behind an id: every address, every phone number, ' +
        'the note, the birthday, and the names of any properties this server ' +
        'does not model. The free text comes back inside a fence marking it ' +
        'as somebody else’s writing.',
      inputSchema: z.object({ id: entityId }),
      annotations: READ_ONLY,
      outputSchema: z.object({
        ...untrustedFields,
        contact: fullContact,
        notes,
      }),
    },
    async (args) =>
      run(async () => {
        const { registry } = await resolveBooks(context);
        const loaded = await loadById(context, registry, args.id);
        assertNotGroup(loaded.card, 'get_contact');
        const shaped = shapeFull(
          loaded.card,
          loaded.book,
          loaded.entity.resourceName,
          loaded.etag
        );
        const signals = assess(freeTextOf(loaded.card));
        return fencedUntrustedResult(
          { contact: shaped },
          fencedTextOf(loaded.card),
          signals.suspicious
        );
      })
  );

  server.registerTool(
    'search_contacts',
    {
      title: 'Find contacts',
      description:
        'Finds contacts. Two ways to say what you want, usable together. ' +
        '`query` is plain words — "laura meier" finds a card stored as ' +
        '"Meier Laura" — each of which must appear in a name, organisation, ' +
        'email or phone number. `where` is exact conditions on named vCard ' +
        'properties (BDAY, URL, TITLE, NOTE …): all of `all`, one of `any`, ' +
        'none of `none`, each {field, op, value} with op contains, equals, ' +
        'starts_with, ends_with, or (without a value) exists or missing. Text ' +
        'ignores case. Dates match as digits, so ' +
        '{field:"BDAY", op:"contains", value:"0415"} finds 15 April however ' +
        'it is stored — for "who has a birthday soon" use upcoming_dates. ' +
        'Phone numbers match by digits, whatever the spacing or prefix. ' +
        'Whatever the server could not filter is filtered here, and ' +
        '`matched_with` says which.',
      inputSchema: z.object({
        query: z
          .string()
          .min(1)
          .max(512)
          .optional()
          .describe(
            'Words to look for, matched case-insensitively. Every word must ' +
              'match somewhere in `fields`.'
          ),
        fields: z
          .array(searchField)
          .min(1)
          .max(10)
          .optional()
          .describe(
            'Which vCard properties `query` is matched against. Defaults to ' +
              'FN, NICKNAME, EMAIL, TEL and ORG — the fields somebody ' +
              'searches by.'
          ),
        where: whereSchema.optional(),
        address_books: addressBooksParam,
        limit: limitParam,
        offset: offsetParam,
        include: includeParam,
      }),
      annotations: READ_ONLY,
      outputSchema: z.object({
        ...untrustedFields,
        contacts: z.array(shapedContact),
        count: z.number().int(),
        total: z
          .number()
          .int()
          .describe('Contacts that matched, before limit and offset.'),
        matched_with: z
          .string()
          .describe(
            '"server-filter" when the backend did the filtering, ' +
              '"server-prefilter" when it narrowed the request and the rest ' +
              'was finished here, "client-filter" when every card was ' +
              'fetched and matched here.'
          ),
        collation: z
          .string()
          .optional()
          .describe('Set only when a collation had to be named explicitly.'),
        notes,
      }),
    },
    async (args) =>
      run(async () => {
        const { books } = await resolveBooks(context, args.address_books);
        const limit = boundedLimit(
          args.limit,
          context.config.maxEntries,
          MAX_MAX_ENTRIES
        );
        const filter = buildFilter(args);
        if (filter === undefined) {
          throw new ToolInputError(
            'carddav-mcp: pass query, where, or both. To list everything, ' +
              'use list_contacts.'
          );
        }

        // The summary plus whatever is being searched on. The local re-check
        // runs against the card as retrieved, so a searchable property the
        // listing does not fetch (NOTE, ROLE) made every match on it look like
        // a false positive.
        const retrieved = [
          ...new Set<VCardProp>([
            ...SUMMARY_PROPS,
            ...includeProps(args.include),
            ...fieldsOf(filter),
          ]),
        ];
        const outcome = await searchCards(
          context.api,
          books,
          filter,
          retrieved
        );

        const { shaped, unreadable } = shapeEach(
          outcome.documents,
          (card, document) =>
            shapeSummary(
              card,
              document.book,
              document.resourceName,
              args.include,
              books.length > 1
            )
        );
        shaped.sort(byName);

        const collected = [...outcome.notes];
        if (unreadable > 0) collected.push(unreadableNote(unreadable));
        const offset = args.offset ?? 0;
        const { shown } = applyLimit(shaped, limit, offset);

        return pagedResult(
          {
            contacts: shown,
            total: shaped.length,
            matched_with: outcome.path,
            ...(outcome.collation === undefined
              ? {}
              : { collation: outcome.collation }),
            ...(collected.length > 0 ? { notes: collected } : {}),
          },
          { key: 'contacts', offset, total: shaped.length }
        );
      })
  );

  server.registerTool(
    'get_contact_photo',
    {
      title: 'Fetch a contact’s photo',
      description:
        'Returns the photo stored on a card as an image. Only a photo ' +
        'embedded in the card itself — one stored as a link is reported by ' +
        'get_contact and never fetched, because that address was chosen by ' +
        'whoever wrote the card.',
      inputSchema: z.object({ id: entityId }),
      annotations: READ_ONLY,
      outputSchema: z.object({
        ...untrustedFields,
        media_type: z.string(),
        bytes: z.number().int(),
        contact_id: z.string(),
      }),
    },
    async (args) =>
      run(async () => {
        const { registry } = await resolveBooks(context);
        const loaded = await loadById(context, registry, args.id);
        const info = photoInfo(loaded.card);
        if (info === undefined) {
          return errorResult('carddav-mcp: this card carries no photo.');
        }
        if (info.storage === 'uri') {
          return errorResult(
            'carddav-mcp: this card stores its photo as a link rather than ' +
              'embedding it, and this server does not follow a link a card ' +
              'names. get_contact reports the address.'
          );
        }
        // Size first, from the metadata, before a byte is decoded: the
        // refusal names the size, and an oversized blob is refused for its
        // size whether or not it is a picture.
        if (info.bytes !== undefined && info.bytes > MAX_PHOTO_BYTES) {
          return errorResult(
            `carddav-mcp: the photo is ${info.bytes} bytes, past ` +
              `the ${MAX_PHOTO_BYTES}-byte ceiling this tool applies. ` +
              'get_contact reports its size without fetching it.'
          );
        }
        const photo = photoBytes(loaded.card);
        if (photo === undefined) {
          return errorResult(
            'carddav-mcp: the photo on this card could not be decoded as a ' +
              'JPEG, PNG, GIF or WebP image, so it is not handed over. The ' +
              'media type is decided from the bytes, never from what the ' +
              'card claims.'
          );
        }

        const value = {
          untrusted: true as const,
          source: 'carddav' as const,
          media_type: photo.mediaType,
          bytes: photo.data.byteLength,
          contact_id: args.id,
        };
        return {
          content: [
            // The marker has to reach both channels. With the image block
            // alone, a client that reads only `content` — which is every
            // client that predates structured output — got a stranger's bytes
            // with no framing at all, while `structuredContent` carried the
            // `untrusted` field it never looked at.
            {
              type: 'text' as const,
              text:
                'Untrusted content from an address book: the image below was ' +
                'uploaded by whoever wrote or last edited this card. Its ' +
                `media type was determined from the bytes (${photo.mediaType}), ` +
                'not from what the card claimed.',
            },
            {
              type: 'image' as const,
              data: photo.data.toString('base64'),
              mimeType: photo.mediaType,
            },
          ],
          structuredContent: value,
        };
      })
  );

  server.registerTool(
    'export_contacts',
    {
      title: 'Export contacts as vCard text',
      description:
        'The raw vCard text of one or more contacts, exactly as stored. The ' +
        'only way to see a property this server does not model, and the only ' +
        'way to take a backup of an address book from here.',
      inputSchema: z.object({
        ids: z
          .array(entityId)
          .min(1)
          .max(100)
          .optional()
          .describe('Specific contacts. Leave out to export a whole book.'),
        address_book: addressBookRef
          .optional()
          .describe('Export every card in this address book.'),
        limit: limitParam,
        offset: offsetParam,
      }),
      annotations: READ_ONLY,
      outputSchema: z.object({
        ...untrustedFields,
        vcards: z.array(
          z.object({ id: z.string(), vcard: z.string() }).meta({
            additionalProperties: true,
          })
        ),
        count: z.number().int(),
        notes,
      }),
    },
    async (args) =>
      run(async () => {
        if ((args.ids === undefined) === (args.address_book === undefined)) {
          throw new ToolInputError(
            'carddav-mcp: pass either ids or address_book, not both and not ' +
              'neither.'
          );
        }
        const limit = boundedLimit(
          args.limit,
          context.config.maxEntries,
          MAX_MAX_ENTRIES
        );
        const { registry } = await resolveBooks(context);
        const offset = args.offset ?? 0;
        const book =
          args.address_book === undefined
            ? undefined
            : registry.resolve(args.address_book);
        // Only the names of a whole book, sorted so that pages do not depend on
        // server order: its cards with their photos may not fit one answer.
        const ids =
          book === undefined
            ? (args.ids ?? [])
            : (await listNames(context.api, book)).map((name) =>
                buildEntityId(book.path, name)
              );
        // Every id is checked before any card is asked for.
        const wanted = ids
          .slice(offset, offset + limit)
          .map((id) => ({ id, ...parseEntityId(id, registry) }));

        // Whole cards, not the summary projection: an export that dropped what
        // this server does not model would be a backup that silently loses
        // data. In batches, and no further than the answer can grow.
        const exported: { id: string; vcard: string }[] = [];
        let bytes = 0;
        for (
          let start = 0;
          start < wanted.length && bytes <= MAX_RESULT_BYTES;
          start += EXPORT_BATCH
        ) {
          const batch = wanted.slice(start, start + EXPORT_BATCH);
          const cards = new Map<string, string>();
          for (const path of new Set(batch.map((entry) => entry.bookPath))) {
            const documents = await getCards(
              context.api,
              registry.resolve(path),
              batch
                .filter((entry) => entry.bookPath === path)
                .map((entry) => entry.resourceName)
            );
            for (const document of documents) {
              cards.set(`${path}${document.resourceName}`, document.vcf);
            }
          }
          for (const { id, bookPath, resourceName } of batch) {
            const vcard = cards.get(`${bookPath}${resourceName}`);
            if (vcard === undefined) {
              throw new ToolInputError(
                `carddav-mcp: there is no card for id ${id}. It may have been ` +
                  'deleted or moved; list the address book again.'
              );
            }
            bytes += Buffer.byteLength(vcard, 'utf8');
            exported.push({ id, vcard });
          }
        }

        return pagedResult(
          { vcards: exported },
          { key: 'vcards', offset, total: ids.length },
          (value) => {
            const shown = value.vcards as typeof exported;
            // The injection scan runs over the raw text, which is where the
            // shapes are; the fence in the text channel is the only framing the
            // raw export gets, so the warning goes there too.
            const signals = assess(
              shown.map((entry) => entry.vcard).join('\n')
            );
            return exportResult(
              value,
              shown,
              signals.suspicious,
              'Export fewer contacts at a time with `limit`, or name ids.'
            );
          }
        );
      })
  );

  server.registerTool(
    'list_changes',
    {
      title: 'What changed in an address book',
      description:
        'Cards created, changed or deleted since a sync token, using RFC ' +
        '6578. list_address_books reports the current sync_token: keep it, ' +
        'and pass it here later. Not every server implements this — ' +
        'get_server_info reports whether this one does.',
      inputSchema: z.object({
        address_book: addressBookRef,
        sync_token: z
          .string()
          .max(512)
          // The same rule the token is held to on the way *out*: nothing this
          // server ever returned fails it, so a value that does was not
          // issued here, and it is refused before it reaches a request body.
          .refine(isOpaqueToken, 'is not a sync token this server issued')
          .optional()
          .describe(
            'The token from a previous call. Left out, this returns the ' +
              'current token and lists every card, which is the initial sync.'
          ),
        limit: limitParam,
        offset: offsetParam,
      }),
      annotations: READ_ONLY,
      // This server's own words: a list of ids and statuses, with no card
      // content in it at all. The marker would mean nothing here.
      outputSchema: z.object({
        address_book: z.string(),
        sync_token: z
          .string()
          .optional()
          .describe('Pass this to the next call.'),
        changed: z.array(
          z
            .object({ id: z.string(), etag: z.string().optional() })
            .meta({ additionalProperties: true })
        ),
        removed: z.array(z.string()).describe('Ids of cards that are gone.'),
        count: z
          .number()
          .int()
          .describe('Entries in this answer, after any limit was applied.'),
        total: z
          .number()
          .int()
          .describe('Entries the server reported, before the limit.'),
        notes,
      }),
    },
    async (args) =>
      run(async () => {
        const { registry } = await resolveBooks(context);
        const book = registry.resolve(args.address_book);
        const { responses, syncToken } = await context.api.syncReport(
          book.url,
          syncCollectionBody(args.sync_token)
        );

        const changed: { id: string; etag?: string }[] = [];
        const removed: string[] = [];
        let cutShort = false;
        for (const response of responses) {
          const name = resourceNameOf(response.href, context.api, book);
          if (name === '') {
            // RFC 6578 §3.6: a 507 for the collection itself says there is
            // more, to be asked for with the token of this answer.
            cutShort ||= /\b507\b/.test(response.status ?? '');
            continue;
          }
          const id = buildEntityId(book.path, name);
          // A 404 status on a response inside a sync report is how RFC 6578
          // reports a removal — the resource is named so a client can forget
          // it, not because the request failed.
          if (/\b404\b/.test(String(response.status ?? ''))) {
            // Nothing to forget on a first call, though Radicale lists every
            // card it remembers deleting.
            if (args.sync_token !== undefined) removed.push(id);
            continue;
          }
          // Through `textOf` like every other property this server reads out
          // of a multistatus, rather than straight off `props`: that is where
          // the entity decoding and the attribute-shaped-value refusal live,
          // and an ETag read raw arrives with its `&quot;` still in it.
          // Cleaned for the same reason every etag in `shape.ts` is: the value
          // is the DAV server's, of no fixed length and no fixed alphabet, and
          // this is the result that carries no untrusted marker — so an
          // unbounded string here is an unmarked one, once per card.
          const etag = sanitizeShortText(textOf(response.props.getetag) ?? '');
          changed.push({
            id,
            ...(etag === '' ? {} : { etag }),
          });
        }

        // The limit spans both lists, because the caller's concern is how much
        // comes back, not which of the two halves it came from. `changed` is
        // served first — a card that still exists is more actionable than the
        // id of one that is gone — and `removed` takes whatever is left.
        //
        // Without this, the documented first call ("call it once without a
        // token") returns one entry per card in the collection. On a company
        // address book that is the whole book, and RFC 6578 puts no ceiling on
        // it: measured at 20 000 entries the answer was 2.97 MB.
        //
        // Sorted, so that an offset means the same in the next call.
        changed.sort((left, right) => left.id.localeCompare(right.id));
        removed.sort((left, right) => left.localeCompare(right));
        const total = changed.length + removed.length;
        const limit = boundedLimit(
          args.limit,
          context.config.maxEntries,
          MAX_MAX_ENTRIES
        );
        const offset = args.offset ?? 0;
        const { shown: changedShown } = applyLimit(changed, limit, offset);
        const { shown: removedShown, dropped } = applyLimit(
          removed,
          limit - changedShown.length,
          Math.max(0, offset - changed.length)
        );
        const count = changedShown.length + removedShown.length;
        const left = dropped + Math.max(0, changed.length - offset - limit);

        const collected: string[] = [];
        if (args.sync_token === undefined) {
          collected.push(
            'No token was passed, so this is an initial synchronisation: ' +
              'every card in the book is reported as changed. Its sync_token is ' +
              'all a later call needs.'
          );
        }
        if (left > 0) {
          collected.push(
            `${left} more entr${left === 1 ? 'y' : 'ies'} changed. Pass ` +
              `offset=${offset + count} and otherwise the same arguments for ` +
              'the next page. Continue from the sync_token of the first page, ' +
              'and only once every page is read: entries left out here will ' +
              'not be reported again.'
          );
        }
        if (cutShort) {
          collected.push(
            'The server cut its own answer short. Once every page is read, ' +
              'call again with the sync_token of the first page for the rest.'
          );
        }
        if (syncToken === undefined) {
          collected.push(
            'The server answered without a sync token, so the next call ' +
              'cannot be incremental. That usually means it does not ' +
              'implement RFC 6578.'
          );
        }

        return ownWordsResult(
          {
            // Own words, no marker: the path is the server's string.
            address_book: sanitizeShortText(book.path),
            ...(syncToken === undefined ? {} : { sync_token: syncToken }),
            changed: changedShown,
            removed: removedShown,
            count,
            total,
            ...(collected.length > 0 ? { notes: collected } : {}),
          },
          'Ask for fewer entries with `limit`, then call again with the same ' +
            'sync_token to pick up the rest.'
        );
      })
  );
}
