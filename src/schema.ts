import { z } from 'zod';

import { hasControlCharacters, MAX_NOTE_CHARS } from './analyze.js';
import { MAX_MAX_ENTRIES } from './config.js';
import { daysInMonth } from './dates.js';
import { VCARD_PROPS } from './dav-xml.js';
import { INCLUDES } from './shape.js';

/**
 * Input schemas more than one tool uses.
 *
 * A shape only one tool takes belongs next to that tool. What lives here is the
 * vocabulary — an id, an address book reference, the contact fields — so that
 * `create_contact` and `update_contact` cannot drift into describing the same
 * field two ways.
 *
 * **Control characters are refused rather than stripped.** A `NOTE` containing
 * a bare CR would end one vCard content line and start another, so a value
 * carrying one is not a value with a cosmetic problem — it is an attempt to
 * write a property nobody asked for, or a paste accident that corrupts the card
 * either way. The character class lives in `analyze.ts` and is shared with the
 * read path, because two copies of it would be two definitions of the same
 * word.
 */

/** Multi-line text a caller may put into a card: a note, a label. */
export const cardText = z
  .string()
  .max(MAX_NOTE_CHARS)
  .refine(
    (value) => !hasControlCharacters(value, { allowNewlines: true }),
    'must not contain control characters'
  );

/** A single-line field: a name, an organisation, a job title, an address. */
export const shortText = z
  .string()
  .max(512)
  .refine(
    (value) => !hasControlCharacters(value),
    'must be a single line without control characters'
  );

/** An id issued by one of the listing tools. */
export const entityId = z
  .string()
  .min(1)
  .max(2048)
  .describe(
    'An id from list_contacts, search_contacts, list_groups or list_changes.'
  );

/** An address book, named the way `list_address_books` prints it. */
export const addressBookRef = z
  .string()
  .min(1)
  .max(2048)
  .describe(
    'An address book id from list_address_books — its collection path. A ' +
      'full URL or the final path segment work too.'
  );

/** Several address books; absent means every one this server may see. */
export const addressBooksParam = z
  .array(addressBookRef)
  .max(64)
  .optional()
  .describe(
    'Which address books to look in. Leave it out for every address book ' +
      'this server may see.'
  );

/** How many entries a listing returns. */
export const limitParam = z
  .number()
  .int()
  .min(1)
  .max(MAX_MAX_ENTRIES)
  .optional()
  .describe(
    'How many entries to return. Defaults to CARDDAV_MAX_CONTACTS, at most ' +
      `${MAX_MAX_ENTRIES}.`
  );

/** Where in a listing to start. */
export const offsetParam = z
  .number()
  .int()
  .min(0)
  .max(100_000)
  .optional()
  .describe(
    'Entries to skip, for the next page: the value the previous answer’s ' +
      'note names.'
  );

/** The confirmation token a guarded tool hands back on its first call. */
export const confirmTokenParam = z
  .string()
  .max(256)
  .optional()
  .describe(
    'Only for a client that cannot show a dialog: the token from this tool’s ' +
      'own previous refusal, quoted back to confirm.'
  );

/** TYPE and preference, which a typed value and an address share. */
const typeInput = {
  // Short: emitted for each of five lists, in two tools.
  type: shortText.optional().describe('e.g. work, home, cell'),
  types: z.array(shortText).max(10).optional().describe('Several of them.'),
  preferred: z.boolean().optional(),
};

/** One typed value on the way in — an email address, a phone number, a URL. */
export const typedInput = z.object({ value: shortText, ...typeInput });

/** A postal address on the way in. */
export const addressInput = z.object({
  ...typeInput,
  po_box: shortText.optional(),
  extended: shortText.optional(),
  street: shortText.optional(),
  locality: shortText.optional().describe('City.'),
  region: shortText.optional().describe('State or province.'),
  postal_code: shortText.optional(),
  country: shortText.optional(),
});

/**
 * A date on the way in, with the year optional.
 *
 * The year is optional because a large share of real birthdays do not have one
 * — a phone writes `BDAY:--0415` when the year was never entered, and a schema
 * that demanded a year would force the caller to invent one. See `formatDate`
 * in `vcard.ts` for what a yearless date becomes in each vCard version.
 */
export const dateInput = z
  .object({
    year: z.number().int().min(1).max(9999).optional(),
    month: z.number().int().min(1).max(12),
    day: z.number().int().min(1).max(31),
  })
  // `month ≤ 12` and `day ≤ 31` checked apart let `BDAY:20260231` through.
  // Without a year the 29th of February is allowed: the year is unknown, and
  // it may well have been a leap year.
  .refine(
    // Without a year a leap year stands in: 29 February may well exist.
    ({ year, month, day }) => day <= daysInMonth(year ?? 2000, month),
    'is not a date that exists'
  );

export const rawVCard = z
  .string()
  .min(1)
  .max(256 * 1024)
  // Line breaks are structure in a vCard and stay; everything else in the
  // control range — NUL, ESC, the C1 block — was the one exception to the
  // rule at the top of this file, and went out in a PUT verbatim.
  .refine(
    (value) => !hasControlCharacters(value, { allowNewlines: true }),
    'must not contain control characters other than line breaks'
  )
  .describe(
    'A complete vCard, for properties the named fields do not cover. On ' +
      'update this replaces the whole card rather than merging into it.'
  );

/** vCard properties `search_contacts` will match against. */
export const searchField = z.enum(VCARD_PROPS);

/** Which extra properties a listing carries. */
export const includeParam = z
  .array(z.enum(INCLUDES))
  .max(4)
  .optional()
  .describe(
    'Extra properties per contact, which cost context: urls, addresses, ' +
      'impp, or all. Names, organisation, title, emails, phones, categories, ' +
      'birthday and anniversary are always there. get_contact has the rest.'
  );
