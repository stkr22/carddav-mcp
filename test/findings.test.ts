import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  call,
  connect,
  dataOf,
  exportOf,
  FakeCardDav,
  textOf,
  vcard,
  type Connected,
  type FakeOptions,
} from './harness.js';

type Entry = Record<string, any>;

let session: Connected | undefined;
let fake: FakeCardDav;

async function open(options: FakeOptions): Promise<Connected> {
  fake = new FakeCardDav(options);
  fake.install();
  session = await connect({}, 'accept');
  return session;
}

afterEach(async () => {
  await session?.close();
  session = undefined;
  vi.unstubAllGlobals();
});

const work = (
  resources: Record<string, string>,
  extra: Record<string, unknown> = {}
): FakeOptions => ({
  books: [{ name: 'work', resources, ...extra }, { name: 'private' }],
});

async function listed(s: Connected, args = {}): Promise<Entry[]> {
  return dataOf(await call(s, 'list_contacts', args)).contacts as Entry[];
}

async function idOf(s: Connected, name: string): Promise<string> {
  return (await listed(s)).find((c) => c.formatted_name === name)?.id;
}

async function found(s: Connected, args: object): Promise<string[]> {
  const data = dataOf(await call(s, 'search_contacts', { ...args }));
  return (data.contacts as Entry[]).map((c) => c.formatted_name);
}

const ADA = vcard({ UID: 'a', FN: 'Ada' });
const BOB = vcard({ UID: 'b', FN: 'Bob' });
const GROUP = vcard({
  UID: 'g',
  FN: 'Team',
  'X-ADDRESSBOOKSERVER-KIND': 'group',
  'X-ADDRESSBOOKSERVER-MEMBER': 'urn:uuid:a',
}).replace('END:', 'X-ADDRESSBOOKSERVER-MEMBER:mailto:x@y.example\r\nEND:');

async function groupId(s: Connected): Promise<string> {
  const data = dataOf(await call(s, 'list_groups'));
  return (data.groups as Entry[])[0]?.id;
}

describe('data loss', () => {
  it('update_group keeps members that are not cards when adding', async () => {
    const s = await open(work({ 'a.vcf': ADA, 'b.vcf': BOB, 'g.vcf': GROUP }));
    await call(s, 'update_group', {
      id: await groupId(s),
      add_members: [await idOf(s, 'Bob')],
    });
    expect(fake.stored('work', 'g.vcf')).toContain('mailto:x@y.example');
  });

  it('update_group counts such a member when set_members drops it', async () => {
    const s = await open(work({ 'a.vcf': ADA, 'b.vcf': BOB, 'g.vcf': GROUP }));
    const data = dataOf(
      await call(s, 'update_group', {
        id: await groupId(s),
        set_members: [await idOf(s, 'Ada')],
      })
    );
    expect(data.removed).toBe(1);
  });

  it('move_contact refuses to move out of a read-only book', async () => {
    const s = await open(work({ 'a.vcf': ADA }, { readOnly: true }));
    const result = await call(s, 'move_contact', {
      id: await idOf(s, 'Ada'),
      destination: 'private',
    });
    expect(textOf(result)).toContain('read-only');
    expect(fake.names('private')).toEqual([]);
    expect(s.prompts).toHaveLength(0);
  });

  it('keeps further ORG units when the organisation changes', async () => {
    const card = vcard({ UID: 'a', FN: 'Ada', ORG: 'Acme;Research;Lab 3' });
    const s = await open(work({ 'a.vcf': card }));
    await call(s, 'update_contact', {
      id: await idOf(s, 'Ada'),
      organization: 'Initech',
    });
    expect(fake.stored('work', 'a.vcf')).toContain(
      'ORG:Initech;Research;Lab 3'
    );
  });

  const PHONES = [
    'BEGIN:VCARD',
    'VERSION:3.0',
    'UID:a',
    'FN:Ada',
    'item1.TEL;TYPE=CELL,VOICE,PREF:111',
    'item1.X-ABLabel:Boat',
    'item2.TEL:222',
    'item2.X-ABLabel:Shed',
    'END:VCARD',
    '',
  ].join('\r\n');

  it('keeps labels and types of an entry passed back by value', async () => {
    const s = await open(work({ 'a.vcf': PHONES }));
    await call(s, 'update_contact', {
      id: await idOf(s, 'Ada'),
      phones: [{ value: '111' }, { value: '333', type: 'home' }],
    });
    // ical.js writes a group name back in upper case.
    const stored = (fake.stored('work', 'a.vcf') ?? '').toUpperCase();
    expect(stored).toContain('ITEM1.TEL;TYPE=CELL,VOICE,PREF:111');
    expect(stored).toContain('ITEM1.X-ABLABEL:BOAT');
    expect(stored).toContain('TEL;TYPE=HOME:333');
    // The removed number takes its label with it.
    expect(stored).not.toContain('SHED');
    expect(stored).not.toContain(':222');
  });

  it('accepts types and preferred as get_contact reports them', async () => {
    const s = await open(work({ 'a.vcf': ADA }));
    await call(s, 'update_contact', {
      id: await idOf(s, 'Ada'),
      phones: [{ value: '1', types: ['work', 'voice'], preferred: true }],
    });
    expect(fake.stored('work', 'a.vcf')).toContain(
      'TEL;TYPE=WORK,VOICE,PREF:1'
    );
  });
});

const many = (count: number, fields: Record<string, string> = {}) =>
  Object.fromEntries(
    Array.from({ length: count }, (_, i) => {
      const n = String(i).padStart(3, '0');
      return [`m${n}.vcf`, vcard({ UID: n, FN: `M${n}`, ...fields })];
    })
  );
const BULK = { TITLE: 'x'.repeat(390), NICKNAME: 'y'.repeat(390) };

describe('wrong answers', () => {
  it.each([
    ['list_contacts', {}],
    ['search_contacts', { query: 'M' }],
  ])('%s trimmed for size pages without gaps', async (tool, args) => {
    const s = await open(work(many(500, { ...BULK, ...BULK })));
    const data = dataOf(await call(s, tool, { ...args, limit: 500 }));
    const shown = (data.contacts as Entry[]).length;
    expect(shown).toBeLessThan(500);
    expect(data.count).toBe(shown);
    expect(String(data.notes)).toContain(`offset=${shown}`);
  });

  it('export_contacts counts what it returns and pages', async () => {
    const s = await open(work(many(500, BULK)));
    const first = exportOf(
      await call(s, 'export_contacts', { address_book: 'work', limit: 500 })
    );
    const shown = (first.vcards as Entry[]).length;
    expect(first.count).toBe(shown);
    expect(String(first.notes)).toContain(`offset=${shown}`);
    const next = exportOf(
      await call(s, 'export_contacts', {
        address_book: 'work',
        limit: 1,
        offset: shown,
      })
    );
    expect((next.vcards as Entry[])[0]?.vcard).toContain(
      `FN:M${String(shown).padStart(3, '0')}`
    );
  });

  it('search_contacts sorts by name', async () => {
    const s = await open(work({ 'a.vcf': BOB, 'b.vcf': ADA }));
    expect(
      await found(s, { where: { all: [{ field: 'UID', op: 'exists' }] } })
    ).toEqual(['Ada', 'Bob']);
  });

  it('counts the members of a group in a listing', async () => {
    const s = await open(work({ 'g.vcf': GROUP }));
    const [group] = await listed(s, { include_groups: true });
    expect(group?.member_count).toBe(2);
  });

  it('does not promise photo presence in a listing', async () => {
    const s = await open(work({}));
    const tools = (await s.client.listTools()).tools;
    const list = tools.find((t) => t.name === 'list_contacts');
    expect(list?.description).not.toContain('whether a photo is present');
  });

  it('reports no birth year for the placeholder 1604', async () => {
    const card = vcard({ UID: 'a', FN: 'Ada', BDAY: '1604-04-15' });
    const s = await open(work({ 'a.vcf': card }));
    const [ada] = await listed(s);
    expect(ada?.birthday).toMatchObject({ month: 4, day: 15 });
    expect(ada?.birthday.year).toBeUndefined();
  });

  it('does not match a date across the year boundary', async () => {
    const s = await open(
      work({
        'a.vcf': vcard({ UID: 'a', FN: 'April', BDAY: '2012-04-01' }),
        'b.vcf': vcard({ UID: 'b', FN: 'December', BDAY: '1990-12-04' }),
        'c.vcf': vcard({ UID: 'c', FN: 'Yearless', BDAY: '--1204' }),
      })
    );
    const where = {
      all: [{ field: 'BDAY', op: 'contains', value: '1204' }],
    };
    expect(await found(s, { where })).toEqual(['December', 'Yearless']);
  });
});

describe('efficiency', () => {
  it('sends compact JSON', async () => {
    const s = await open(work({ 'a.vcf': ADA }));
    expect(textOf(await call(s, 'list_contacts'))).not.toContain('\n');
  });

  it('leaves write-only bookkeeping out of a listing', async () => {
    const s = await open(work({ 'a.vcf': ADA }));
    const [one] = await listed(s, { address_books: ['work'] });
    expect(Object.keys(one ?? {}).toSorted()).toEqual(['formatted_name', 'id']);
    const [across] = await listed(s);
    expect(across?.address_book).toBeDefined();
  });

  it.each(['01701234567', '+491701234567', '0049 170 1234567', '1234567'])(
    'finds a phone number written as %s',
    async (query) => {
      const card = vcard({ UID: 'a', FN: 'Ada', TEL: '+49 170 123-4567' });
      const s = await open(work({ 'a.vcf': card, 'b.vcf': BOB }));
      expect(await found(s, { query })).toEqual(['Ada']);
    }
  );

  it('probes features without reading the address book', async () => {
    const s = await open(work({ 'a.vcf': ADA }));
    const data = dataOf(await call(s, 'get_server_info'));
    expect(data.features).toEqual({
      addressbook_query: true,
      sync_collection: true,
    });
    const reports = fake.requests.filter((r) => r.method === 'REPORT');
    expect(reports).toHaveLength(1);
    expect(reports[0]?.body).toContain('prop-filter');
  });

  it('queries several address books at once', async () => {
    const s = await open({
      books: [{ name: 'a' }, { name: 'b' }, { name: 'c' }],
    });
    await listed(s);
    let active = 0;
    let most = 0;
    const real = globalThis.fetch;
    vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
      most = Math.max(most, (active += 1));
      await new Promise((resolve) => setTimeout(resolve, 5));
      const response = await real(url, init);
      active -= 1;
      return response;
    });
    await listed(s);
    expect(most).toBe(2);
  });

  it('exports by id with one request per address book', async () => {
    const s = await open(work({ 'a.vcf': ADA, 'b.vcf': BOB }));
    const ids = [await idOf(s, 'Bob'), await idOf(s, 'Ada')];
    fake.requests.length = 0;
    const data = exportOf(await call(s, 'export_contacts', { ids }));
    expect((data.vcards as Entry[]).map((v) => v.id)).toEqual(ids);
    expect(fake.requests.filter((r) => r.method === 'GET')).toHaveLength(0);
    expect(fake.requests.filter((r) => r.method === 'REPORT')).toHaveLength(1);
  });

  it('list_groups pages with offset', async () => {
    const second = GROUP.replace('UID:g', 'UID:h').replace('Team', 'Zoo');
    const s = await open(work({ 'g.vcf': GROUP, 'h.vcf': second }));
    const data = dataOf(await call(s, 'list_groups', { offset: 1 }));
    expect((data.groups as Entry[]).map((g) => g.name)).toEqual(['Zoo']);
  });
});
