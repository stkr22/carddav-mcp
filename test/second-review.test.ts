import { afterEach, describe, expect, it, vi } from 'vitest';

import { CardDavApi } from '../src/api.js';
import { Discovery } from '../src/discovery.js';
import {
  call,
  connect,
  dataOf,
  exportOf,
  FakeCardDav,
  ORIGIN,
  testConfig,
  textOf,
  USER,
  vcard,
  type Connected,
  type FakeOptions,
} from './harness.js';

type Entry = Record<string, any>;

let session: Connected | undefined;
let fake: FakeCardDav;

async function open(
  resources: Record<string, string>,
  extra: FakeOptions = {},
  config = {}
): Promise<Connected> {
  fake = new FakeCardDav({
    books: [{ name: 'work', resources }, { name: 'private' }],
    ...extra,
  });
  fake.install();
  session = await connect(config, 'accept');
  return session;
}

afterEach(async () => {
  await session?.close();
  session = undefined;
  vi.unstubAllGlobals();
});

const raw = (version: string, ...lines: string[]): string =>
  ['BEGIN:VCARD', `VERSION:${version}`, ...lines, 'END:VCARD', ''].join('\r\n');

async function first(
  s: Connected,
  tool = 'list_contacts',
  key = 'contacts'
): Promise<Entry> {
  return (dataOf(await call(s, tool)) as Entry)[key][0];
}

async function found(s: Connected, args: object): Promise<string[]> {
  const data = dataOf(await call(s, 'search_contacts', { ...args }));
  return (data.contacts as Entry[]).map((c) => c.formatted_name);
}

const stored = (name = 'a.vcf'): string => fake.stored('work', name) ?? '';

const discover = (options: FakeOptions): Discovery => {
  fake = new FakeCardDav(options);
  fake.install();
  return new Discovery(new CardDavApi(testConfig()), testConfig());
};

const team = (version: string, member: string): string =>
  version === '4.0'
    ? raw(version, 'UID:g', 'FN:Team', 'KIND:group', `MEMBER:${member}`)
    : raw(
        version,
        'UID:g',
        'FN:Team',
        'X-ADDRESSBOOKSERVER-KIND:group',
        `X-ADDRESSBOOKSERVER-MEMBER:${member}`
      );

const removed = (name: string): string =>
  `<response><href>/${USER}/work/${name}</href><status>HTTP/1.1 404 Not Found</status></response>`;
describe('discovery', () => {
  it.each([403, 404, 405])(
    'tries the well-known route when the root answers %i',
    async (status) => {
      const discovery = discover({
        failWhen: (_method, url) =>
          url === `${ORIGIN}/`
            ? { status }
            : url.endsWith('/.well-known/carddav')
              ? {
                  status: 301,
                  headers: { location: `/${USER}/principal/` },
                }
              : url.endsWith('/principal/')
                ? {
                    status: 207,
                    body: `<?xml version="1.0"?><multistatus xmlns="DAV:"><response><href>/x</href><propstat><prop><current-user-principal><href>/${USER}/</href></current-user-principal></prop><status>HTTP/1.1 200 OK</status></propstat></response></multistatus>`,
                  }
                : undefined,
      });
      expect((await discovery.registry()).allowed()).toHaveLength(2);
    }
  );

  it('reports a network failure and recovers from it', async () => {
    const discovery = discover({});
    const real = globalThis.fetch;
    vi.stubGlobal('fetch', () => Promise.reject(new TypeError('fetch failed')));
    await expect(discovery.registry()).rejects.toThrow('fetch failed');
    vi.stubGlobal('fetch', real);
    expect((await discovery.registry()).allowed()).toHaveLength(2);
  });

  it('walks again after it had to guess the home set', async () => {
    let broken = true;
    const discovery = discover({
      failWhen: (method) =>
        broken && method === 'PROPFIND' ? { status: 404 } : undefined,
    });
    await expect(discovery.registry()).rejects.toThrow('404');
    broken = false;
    expect((await discovery.registry()).allowed()).toHaveLength(2);
  });
});

describe('an update keeps what it was not asked to change', () => {
  it('N: list components and parameters', async () => {
    const s = await open({
      'a.vcf': raw(
        '3.0',
        'UID:a',
        'FN:John',
        'N;LANGUAGE=en:Stevenson;John;Philip,Paul;Dr.;Jr.,M.D.'
      ),
    });
    const { id } = await first(s);
    const data = dataOf(
      await call(s, 'update_contact', { id, given_name: 'Jon' })
    );
    expect(stored()).toContain(
      'N;LANGUAGE=en:Stevenson;Jon;Philip,Paul;Dr.;Jr.,M.D.'
    );
    expect(JSON.stringify(data.notes)).toContain('Pass formatted_name');
  });

  it('a value passed back as it was shown', async () => {
    const s = await open({
      'a.vcf': raw(
        '3.0',
        'UID:a',
        'FN:Ada',
        'TEL;TYPE=CELL,PREF:\u202a+49 171 1\u202c',
        'URL;TYPE=WORK:https://u:secret@h.example/'
      ),
    });
    const { id } = await first(s);
    const shown = dataOf(await call(s, 'get_contact', { id })).contact as Entry;
    await call(s, 'update_contact', {
      id,
      phones: shown.phones,
      urls: shown.urls,
    });
    expect(stored()).toContain('TEL;TYPE=CELL,PREF:\u202a+49 171 1\u202c');
    expect(stored()).toContain('URL;TYPE=WORK:https://u:secret@h.example/');
  });

  it('an address passed back, and types on a new one', async () => {
    const s = await open({
      'a.vcf': raw(
        '3.0',
        'UID:a',
        'FN:Ada',
        'item1.ADR;TYPE=HOME,PREF:;;Main 1;Berlin;;1;DE',
        'item1.X-ABLabel:Boat',
        'item2.ADR:;;Old 2;Bonn;;2;DE',
        'item2.X-ABADR:de'
      ),
    });
    const { id } = await first(s);
    const shown = dataOf(await call(s, 'get_contact', { id })).contact as Entry;
    await call(s, 'update_contact', {
      id,
      addresses: [
        shown.addresses[0],
        { street: 'New 3', types: ['work', 'postal'] },
      ],
    });
    const card = stored().toUpperCase();
    expect(card).toContain('ITEM1.ADR;TYPE=HOME,PREF:;;MAIN 1;BERLIN;;1;DE');
    expect(card).toContain('ITEM1.X-ABLABEL:BOAT');
    expect(card).toContain('ADR;TYPE=WORK,POSTAL:;;NEW 3;;;;');
    expect(card).not.toContain('ITEM2');
  });

  it('reports success for a 4.0 card that already has a REV', async () => {
    const s = await open({
      'a.vcf': raw('4.0', 'UID:a', 'FN:Ada', 'REV:20200101T000000Z'),
    });
    const { id } = await first(s);
    const data = dataOf(await call(s, 'update_contact', { id, title: 'x' }));
    expect(data.updated).toBe(true);
    expect((data.contact as Entry).revised).not.toContain('2020');
    expect(stored().match(/REV:\d{8}T\d{6}Z/g)).toHaveLength(1);
  });

  it('answers with the date it just wrote to a 4.0 card', async () => {
    const s = await open({ 'a.vcf': raw('4.0', 'UID:a', 'FN:Ada') });
    const { id } = await first(s);
    const answer = dataOf(
      await call(s, 'update_contact', {
        id,
        birthday: { month: 2, day: 29 },
        anniversary: { year: 1990, month: 5, day: 3 },
      })
    );
    const contact = answer.contact as Entry;
    expect(contact.birthday).toMatchObject({ month: 2, day: 29 });
    expect(contact.anniversary).toMatchObject({
      year: 1990,
      month: 5,
      day: 3,
    });
    expect(stored()).toContain('BDAY:--0229\r\n');
    expect(stored()).toContain('ANNIVERSARY:19900503\r\n');
  });

  it('a graded vCard 4.0 preference', async () => {
    const s = await open({
      'a.vcf': raw('4.0', 'UID:a', 'FN:Ada', 'EMAIL;PREF=2:a@x.example'),
    });
    const { id } = await first(s);
    await call(s, 'update_contact', {
      id,
      emails: [{ value: 'a@x.example', type: 'home' }],
    });
    expect(stored()).toMatch(/PREF=2/);
  });
});

describe('group membership', () => {
  it.each([
    ['4.0', 'urn:uuid:4fbe', 'urn:uuid:4fbe'],
    ['3.0', 'E621-F8:ABPerson', 'urn:uuid:E621-F8:ABPerson'],
    ['3.0', 'abc', 'abc'],
  ])('%s: resolves and removes UID %s', async (version, uid, member) => {
    const s = await open({
      'a.vcf': raw(version, `UID:${uid}`, 'FN:Ada'),
      'g.vcf': team(version, member),
    });
    const contact = await first(s);
    const { id } = await first(s, 'list_groups', 'groups');
    const group = dataOf(await call(s, 'get_group', { id }));
    expect(group.unresolved).toBe(0);
    const again = dataOf(
      await call(s, 'update_group', { id, add_members: [contact.id] })
    );
    expect(again.added).toBe(0);
    const data = dataOf(
      await call(s, 'update_group', { id, remove_members: [contact.id] })
    );
    expect(data.removed).toBe(1);
    expect(stored('g.vcf')).not.toContain('MEMBER:');
  });

  it('writes an Apple UID as a urn:uuid reference', async () => {
    const s = await open({
      'a.vcf': raw('3.0', 'UID:E621-F8:ABPerson', 'FN:Ada'),
    });
    const { id } = await first(s);
    const data = dataOf(
      await call(s, 'create_group', {
        address_book: 'work',
        name: 'Team',
        members: [id],
      })
    );
    expect((data.group as Entry).members[0].reference).toBe(
      'urn:uuid:E621-F8:ABPerson'
    );
  });
});

describe('a bare CR never reaches a card', () => {
  it('in a group note', async () => {
    const s = await open({});
    await call(s, 'create_group', {
      address_book: 'work',
      name: 'Team',
      note: 'one\r\ntwo\rTEL:666',
    });
    const [name] = fake.names('work');
    expect(stored(name)).toContain('NOTE:one\\ntwo\\nTEL:666');
    const { id } = await first(s, 'list_groups', 'groups');
    await call(s, 'update_group', { id, note: 'x\rTEL:667' });
    expect(stored(name)).toContain('NOTE:x\\nTEL:667');
  });

  it('in raw_vcard, where it hid a group marker', async () => {
    const s = await open({});
    const result = await call(s, 'create_contact', {
      address_book: 'work',
      raw_vcard: raw('3.0', 'FN:x', 'NOTE:y\rKIND:group'),
    });
    expect(textOf(result)).toContain('is a group card');
    expect(fake.names('work')).toEqual([]);
  });
});

describe('what cannot be written is refused before anybody is asked', () => {
  it('move_contact makes no copy without a usable ETag', async () => {
    const s = await open(
      { 'a.vcf': vcard({ UID: 'a', FN: 'Ada' }) },
      { weakEtags: true }
    );
    const { id } = await first(s);
    const result = await call(s, 'move_contact', {
      id,
      destination: 'private',
    });
    expect(textOf(result)).toContain('no usable ETag');
    expect(fake.names('private')).toEqual([]);
    expect(s.prompts).toHaveLength(0);
  });
});

describe('search', () => {
  it.each([
    ['089 123456', '+49 89 123456'],
    ['030 1234', '+49 (0)30 1234'],
    ['+49 171 123456', '+49 (0)171 123456'],
    ['+4917112345', '+49 (0) 171 12345'.replace('(0) ', '(0)')],
  ])('finds %s stored as %s', async (query, TEL) => {
    const s = await open({
      'a.vcf': vcard({ UID: 'a', FN: 'Ada', TEL }),
      'b.vcf': vcard({ UID: 'b', FN: 'Bob', TEL: '+44 20 7946 0101' }),
    });
    expect(await found(s, { query })).toEqual(['Ada']);
  });

  it('does not read 0000 as "contains a zero"', async () => {
    const s = await open({
      'a.vcf': vcard({ UID: 'a', FN: 'Ada', TEL: '+49 30 1234' }),
    });
    const where = { all: [{ field: 'TEL', op: 'contains', value: '0000' }] };
    expect(await found(s, { where })).toEqual([]);
  });

  it('compares equals with one component of ORG', async () => {
    const s = await open({
      'a.vcf': vcard({ UID: 'a', FN: 'Ada', ORG: 'Acme;Research' }),
    });
    const where = { all: [{ field: 'ORG', op: 'equals', value: 'acme' }] };
    expect(await found(s, { where })).toEqual(['Ada']);
  });

  it('falls back when the server refuses the filter as unsupported', async () => {
    const s = await open(
      { 'a.vcf': vcard({ UID: 'a', FN: 'Ada' }) },
      {
        failWhen: (method, _url, index) =>
          method === 'REPORT' &&
          fake.requests[index]?.body?.includes('prop-filter') === true
            ? {
                status: 403,
                body: '<?xml version="1.0"?><D:error xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:carddav"><C:supported-filter/></D:error>',
              }
            : undefined,
      }
    );
    expect(await found(s, { query: 'ada' })).toEqual(['Ada']);
  });
});

describe('list_changes', () => {
  const three = {
    'a.vcf': vcard({ UID: 'a', FN: 'A' }),
    'b.vcf': vcard({ UID: 'b', FN: 'B' }),
    'c.vcf': vcard({ UID: 'c', FN: 'C' }),
  };

  it('pages through everything', async () => {
    const s = await open(three);
    const page = async (offset: number): Promise<Entry> =>
      dataOf(
        await call(s, 'list_changes', {
          address_book: 'work',
          sync_token: 'sync-0',
          limit: 2,
          offset,
        })
      );
    const one = await page(0);
    expect(JSON.stringify(one.notes)).toContain('offset=2');
    const two = await page(2);
    expect(two.notes).toBeUndefined();
    const ids = [...one.changed, ...two.changed].map((c: Entry) => c.id);
    expect(new Set(ids).size).toBe(3);
  });

  it('leaves deleted cards out of an initial synchronisation', async () => {
    // Radicale answers the first report with its tombstones as well.
    const body =
      '<?xml version="1.0"?><multistatus xmlns="DAV:">' +
      `<response><href>/${USER}/work/a.vcf</href><propstat><prop><getetag>"1"</getetag></prop><status>HTTP/1.1 200 OK</status></propstat></response>` +
      `${removed('b.vcf')}<sync-token>t</sync-token></multistatus>`;
    const s = await open(
      {},
      {
        failWhen: (method) =>
          method === 'REPORT' ? { status: 207, body } : undefined,
      }
    );
    const answer = dataOf(
      await call(s, 'list_changes', { address_book: 'work' })
    );
    expect([answer.removed, answer.total]).toEqual([[], 1]);
  });

  it('continues into the removed entries', async () => {
    const body =
      '<?xml version="1.0"?><multistatus xmlns="DAV:">' +
      `<response><href>/${USER}/work/a.vcf</href><propstat><prop><getetag>"1"</getetag></prop><status>HTTP/1.1 200 OK</status></propstat></response>` +
      `${removed('b.vcf')}${removed('c.vcf')}` +
      `<response><href>/${USER}/work/</href><status>HTTP/1.1 507 Insufficient Storage</status></response>` +
      '<sync-token>http://x.example/?a=1&amp;b=2</sync-token></multistatus>';
    const s = await open(
      {},
      {
        failWhen: (method) =>
          method === 'REPORT' ? { status: 207, body } : undefined,
      }
    );
    const page = async (offset: number): Promise<Entry> =>
      dataOf(
        await call(s, 'list_changes', {
          address_book: 'work',
          sync_token: 't',
          limit: 1,
          offset,
        })
      );
    const pages = [await page(0), await page(1), await page(2)];
    expect(pages.map((p) => [p.changed.length, p.removed.length])).toEqual([
      [1, 0],
      [0, 1],
      [0, 1],
    ]);
    expect(pages[1]?.removed).not.toEqual(pages[2]?.removed);
    expect(pages.map((p) => /(\d+) more/.exec(p.notes.join())?.[1])).toEqual([
      '2',
      '1',
      undefined,
    ]);
    expect(pages[2]?.notes.join()).toContain('cut its own answer short');
    // Decoded, or the next call would escape the ampersand twice.
    expect(pages[0]?.sync_token).toBe('http://x.example/?a=1&b=2');
  });
});

describe('large cards', () => {
  const PHOTO = `PHOTO;ENCODING=b;TYPE=JPEG:${'A'.repeat(1_500_000)}`;

  it('get_contact reads a card whose photo is past 1 MiB', async () => {
    const s = await open({ 'a.vcf': raw('3.0', 'UID:a', 'FN:Ada', PHOTO) });
    const { id } = await first(s);
    const data = dataOf(await call(s, 'get_contact', { id }));
    expect((data.contact as Entry).photo.bytes).toBeGreaterThan(1_000_000);
  });

  it('an export names the card that does not fit and how to pass it', async () => {
    const s = await open({
      'a.vcf': raw('3.0', 'UID:a', 'FN:Ada', PHOTO),
      'b.vcf': vcard({ UID: 'b', FN: 'Bob' }),
    });
    const args = { address_book: 'work' };
    const refused = await call(s, 'export_contacts', args);
    expect(textOf(refused)).toContain('offset=1');
    const rest = exportOf(
      await call(s, 'export_contacts', { ...args, offset: 1 })
    );
    expect(rest.vcards).toHaveLength(1);
  });

  it('an export of a book fetches only the cards of the page', async () => {
    const s = await open(
      Object.fromEntries(
        ['a', 'b', 'c'].map((n) => [`${n}.vcf`, vcard({ UID: n, FN: n })])
      )
    );
    await call(s, 'export_contacts', { address_book: 'work', limit: 1 });
    const reports = fake.requests.filter((r) => r.method === 'REPORT');
    expect(reports.map((r) => r.body?.includes('address-data'))).toEqual([
      false,
      true,
    ]);
    expect(reports[1]?.body?.match(/<D:href>/g)).toHaveLength(1);
  });

  it('a note this server accepts can be read back whole', async () => {
    const note = 'x'.repeat(8000);
    const s = await open({ 'a.vcf': vcard({ UID: 'a', FN: 'Ada' }) });
    const { id } = await first(s);
    await call(s, 'update_contact', { id, note });
    const data = dataOf(await call(s, 'get_contact', { id }));
    expect((data.contact as Entry).note).toBe(note);
  });
});

describe('listings carry only what the card states', () => {
  it('omits empty types, a false preference, the photo and REV', async () => {
    const s = await open({
      'a.vcf': raw(
        '3.0',
        'UID:a',
        'FN:Ada',
        'EMAIL:a@x.example',
        'EMAIL;TYPE=WORK,PREF:b@x.example',
        'REV:20260101T000000Z',
        'PHOTO;VALUE=uri:https://x.example/a.jpg'
      ),
    });
    const { id: _id, address_book: _book, ...rest } = await first(s);
    expect(rest).toEqual({
      formatted_name: 'Ada',
      emails: [
        { value: 'a@x.example' },
        { value: 'b@x.example', types: ['work', 'pref'], preferred: true },
      ],
    });
  });
});
