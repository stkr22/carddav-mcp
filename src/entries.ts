import { CardDavApiError, type CardDavApi } from './api.js';
import { resourceUrl, type AddressBookEntry } from './books.js';
import {
  addressbookMultigetBody,
  addressbookNamesBody,
  addressbookQueryBody,
  addressbookSearchBody,
  textOf,
  type VCardProp,
} from './dav-xml.js';
import { ToolInputError } from './errors.js';
import { matchesFilter, planServerFilter, type Node } from './filter.js';
import { parseVCard, type ICAL } from './vcard.js';

/**
 * The read pipeline: query a collection, get cards back, shape them.
 *
 * Everything here works on whole `ResourceDocument`s — the card as the server
 * sent it, plus the two things needed to address and guard it. Shaping happens
 * one layer up, in `shape.ts`, so that the write path can reuse the loading
 * half without going anywhere near a projection.
 */

/** One card as the server returned it. */
export interface ResourceDocument {
  book: AddressBookEntry;
  resourceName: string;
  vcf: string;
  etag: string | undefined;
}

/**
 * The resource name inside a collection, from the href the server sent.
 *
 * Kept percent-encoded exactly as received: the name is appended to the
 * collection URL to reach the resource again, so decoding it here would produce
 * a URL that does not resolve.
 *
 * The href is a value the server chose, so it gets the same two checks every
 * other server-supplied link gets. `resolveHref` pins it to the configured
 * origin. The parent-directory check is the one that matters here: a REPORT is
 * issued against one collection, and a response naming a resource in a
 * different one would otherwise be filed under the address book that was asked
 * — so a card out of a collection the operator fenced off would be listed as
 * belonging to one they allowed, with an id that then reads a different
 * resource. Empty means "not from this collection, drop it".
 */
export function resourceNameOf(
  href: string,
  api: Pick<CardDavApi, 'resolveHref'>,
  book: Pick<AddressBookEntry, 'url' | 'path'>
): string {
  let resolved: URL;
  try {
    resolved = new URL(api.resolveHref(href, book.url));
  } catch {
    return '';
  }
  // A query or a fragment ends the path, so `/dav/work/a?b.vcf` has the
  // pathname `/dav/work/a` — it sits in the right collection and would have
  // been filed as the resource `a`, an id addressing something the href never
  // named. `resourceUrl` refuses these on the writing end; this is the same
  // refusal on the reading end, where the id is minted.
  if (resolved.search !== '' || resolved.hash !== '') return '';
  const path = resolved.pathname;
  // The same two conditions `resourceUrl` asserts, because the two functions
  // answer the same question from opposite ends: the name sits directly inside
  // the collection, and it is not the collection itself. An href equal to the
  // collection would otherwise file the collection's own name as a resource.
  //
  // `lastIndexOf`, not `replace(/[^/]*$/, '')`: that regex is retried from
  // every position of the final segment and consumes the rest of the string
  // each time, so a server that puts an 80 000-character segment in an href
  // — one `<D:response>` in a listing — cost two seconds here, and a segment
  // filling the 16 MiB multistatus ceiling cost hours. `parseMultiStatus` now
  // also refuses an href past `MAX_HREF_CHARS`, so this is the second guard.
  const parent = path.slice(0, path.lastIndexOf('/') + 1);
  if (parent !== book.path || path === book.path) return '';
  return path.slice(parent.length);
}

/** The resource name of every card in a book, without fetching a card. */
export async function listNames(
  api: CardDavApi,
  book: AddressBookEntry
): Promise<string[]> {
  const responses = await api.report(book.url, 1, addressbookNamesBody());
  return responses
    .map((response) => resourceNameOf(response.href, api, book))
    .filter((name) => name !== '')
    .toSorted();
}

/** Runs a REPORT against one address book and collects the cards. */
async function queryBook(
  api: CardDavApi,
  book: AddressBookEntry,
  body: string
): Promise<ResourceDocument[]> {
  const responses = await api.report(book.url, 1, body);
  const documents: ResourceDocument[] = [];
  for (const response of responses) {
    const data = response.props['address-data'];
    if (typeof data !== 'string' || data.length === 0) continue;
    const name = resourceNameOf(response.href, api, book);
    if (name === '') continue;
    documents.push({
      book,
      resourceName: name,
      vcf: data,
      // Through `textOf` like every other property, so it is entity-decoded
      // and never carries what an attribute-shaped value could smuggle.
      etag: textOf(response.props.getetag),
    });
  }
  return documents;
}

/** Every card in the named address books, retrieving only `props` per card. */
export async function listCards(
  api: CardDavApi,
  books: readonly AddressBookEntry[],
  props?: readonly VCardProp[]
): Promise<ResourceDocument[]> {
  const body = addressbookQueryBody(props);
  const perBook = await mapBooks(books, (book) => queryBook(api, book, body));
  return perBook.flat();
}

/** How many address books are queried at once. */
const BOOK_CONCURRENCY = 4;

/**
 * `fn` over every book, answers in the order asked. The first goes alone: with a
 * refused password it throws before others can add to the provider's count of
 * failed logins. The rest go a few at a time.
 */
async function mapBooks<T>(
  books: readonly AddressBookEntry[],
  fn: (book: AddressBookEntry) => Promise<T>
): Promise<T[]> {
  const out: T[] = [];
  let size = 1;
  for (let index = 0; index < books.length;) {
    const batch = books.slice(index, index + size);
    out.push(...(await Promise.all(batch.map(fn))));
    index += size;
    size = BOOK_CONCURRENCY;
  }
  return out;
}

/** Cards named by resource, fetched in one `addressbook-multiget`. */
export async function getCards(
  api: CardDavApi,
  book: AddressBookEntry,
  resourceNames: readonly string[]
): Promise<ResourceDocument[]> {
  const hrefs = resourceNames.map((name) => resourceUrl(book, name));
  return queryBook(api, book, addressbookMultigetBody(hrefs));
}

/**
 * Listing order, shared so that a page boundary means the same everywhere. The
 * id decides between equal names, since server order may differ between calls.
 */
export function byName(
  left: Record<string, unknown>,
  right: Record<string, unknown>
): number {
  return (
    String(left.formatted_name ?? left.name ?? '').localeCompare(
      String(right.formatted_name ?? right.name ?? '')
    ) || String(left.id).localeCompare(String(right.id))
  );
}

/**
 * Parses and shapes each card, counting the ones that fail.
 *
 * Both inside the guard: a card that parses and then fails to shape is one bad
 * card among many, not a reason to answer nothing. `shape` returns undefined to
 * leave a card out.
 */
export function shapeEach(
  documents: readonly ResourceDocument[],
  shape: (
    card: ICAL.Component,
    document: ResourceDocument
  ) => Record<string, unknown> | undefined
): { shaped: Record<string, unknown>[]; unreadable: number } {
  const shaped: Record<string, unknown>[] = [];
  let unreadable = 0;
  for (const document of documents) {
    try {
      const card = parseVCard(document.vcf, 'a card in the address book');
      const entry = shape(card, document);
      if (entry !== undefined) shaped.push(entry);
    } catch {
      unreadable += 1;
    }
  }
  return { shaped, unreadable };
}

/**
 * Which way a search result was arrived at, reported in the answer.
 *
 * `server-prefilter` is the middle case: the server narrowed the request to a
 * superset of the answer — all it can do for a filter RFC 6352 has no way to
 * say — and the rest was finished here.
 */
export type SearchPath = 'server-filter' | 'server-prefilter' | 'client-filter';

export interface SearchOutcome {
  documents: ResourceDocument[];
  path: SearchPath;
  /** Set when a collation had to be named explicitly on the retry. */
  collation?: string;
  notes: string[];
}

/**
 * Runs a search across several address books.
 *
 * Three things happen here that are not obvious, and each of them exists
 * because a real server behaves differently from the specification's reading.
 *
 * **The server filter is not trusted to be exact.** Radicale implements
 * `addressbook-query` filtering only partially, and a server that returns too
 * much is indistinguishable from one that matched properly — the caller would
 * simply see wrong hits. So whatever comes back is checked again locally
 * against the same criteria. The cost is a comparison per card; the benefit is
 * that the answer means the same thing on every backend. For a filter the wire
 * format cannot express (`filter.ts`) the server sends a superset and this is
 * where it becomes exact.
 *
 * **A collation the server refuses is retried once.** RFC 6352 lets a server
 * reject an unsupported collation with a `supported-collation` precondition.
 * Omitting the attribute takes the server's default, which both Radicale and
 * sabre/dav answer case-insensitively; where that is refused, `i;unicode-casemap`
 * — the CardDAV default — is named explicitly.
 *
 * **A server that cannot filter at all falls back to listing.** A 400, a 501 or
 * a `supported-filter` precondition on the query means this backend does not do `text-match`, which is a
 * legitimate if unhelpful position. Fetching the collection and filtering here
 * is slower and always correct, and the answer says which path was taken so
 * nobody has to guess why a search took four seconds. The same listing is what
 * a filter with nothing safe to send (a negation, a date) costs.
 *
 * `props` must include every property the filter reads: the re-check runs
 * against the card as retrieved.
 */
export async function searchCards(
  api: CardDavApi,
  books: readonly AddressBookEntry[],
  filter: Node,
  props?: readonly VCardProp[]
): Promise<SearchOutcome> {
  const notes: string[] = [];
  let path: SearchPath = 'server-filter';
  let collation: string | undefined;

  const plan = planServerFilter(filter);
  if (plan === undefined) {
    path = 'client-filter';
    notes.push(
      'This filter cannot be narrowed on the server (it negates a condition ' +
        'or compares a date or a phone number), so every card was fetched and ' +
        'matched here.'
    );
  } else if (!plan.exact) {
    path = 'server-prefilter';
  }

  // Bound once. Under `exactOptionalPropertyTypes` an absent `props` has to be
  // an absent *key*, not a key holding `undefined`.
  const narrowing = props === undefined ? {} : { props };

  const perBook = await mapBooks(books, async (book) => {
    let documents: ResourceDocument[];
    try {
      documents = await queryBook(
        api,
        book,
        plan === undefined
          ? addressbookQueryBody(props)
          : addressbookSearchBody(plan.filters, {
              ...narrowing,
              test: plan.test,
            })
      );
    } catch (error) {
      if (
        plan !== undefined &&
        error instanceof CardDavApiError &&
        error.precondition === 'supported-collation'
      ) {
        collation = 'i;unicode-casemap';
        documents = await queryBook(
          api,
          book,
          addressbookSearchBody(plan.filters, {
            ...narrowing,
            collation,
            test: plan.test,
          })
        );
        notes.push(
          `${book.path} refused the default collation, so the search named ` +
            `${collation} explicitly.`
        );
      } else if (
        plan !== undefined &&
        error instanceof CardDavApiError &&
        (error.status === 400 ||
          error.status === 501 ||
          error.precondition === 'supported-filter')
      ) {
        path = 'client-filter';
        documents = await queryBook(api, book, addressbookQueryBody(props));
        notes.push(
          `${book.path} does not support server-side search, so every card in ` +
            'it was fetched and matched here instead.'
        );
      } else {
        throw error;
      }
    }
    return documents;
  });
  const all = perBook.flat();

  // The local pass, always. See the docblock: a server that returns too much
  // looks exactly like one that matched correctly.
  const matched = all.filter((document) => {
    try {
      const card = parseVCard(document.vcf, 'a card in the search result');
      return matchesFilter(card, filter);
    } catch {
      // An unreadable card cannot be matched, and dropping it here is right:
      // it would fail again in shaping, and a search is not the place to
      // surface somebody's decade-old broken export. The match is inside the
      // guard with the parse because the parser is lazy and a value it cannot
      // decode throws on the read.
      return false;
    }
  });

  if (path === 'server-filter' && matched.length < all.length) {
    notes.push(
      `${all.length - matched.length} card(s) the server returned did not ` +
        'actually match and were dropped here.'
    );
  }

  return {
    documents: matched,
    path,
    ...(collation === undefined ? {} : { collation }),
    notes,
  };
}

/**
 * Loads one card by id.
 *
 * This is the only way a write ever obtains a card, and it always fetches the
 * whole thing — which keeps a partially-retrieved listing entry out of a write.
 */
export async function loadCard(
  api: CardDavApi,
  book: AddressBookEntry,
  resourceName: string
): Promise<{ card: ICAL.Component; etag: string | undefined }> {
  const { vcf, etag } = await api.get(resourceUrl(book, resourceName));
  return { card: parseVCard(vcf, 'the stored card'), etag };
}

/** Refuses a limit outside the configured bounds. */
export function boundedLimit(
  limit: number | undefined,
  fallback: number,
  max: number
): number {
  if (limit === undefined) return fallback;
  if (!Number.isInteger(limit) || limit < 1 || limit > max) {
    throw new ToolInputError(
      `carddav-mcp: limit must be a whole number between 1 and ${max}.`
    );
  }
  return limit;
}
