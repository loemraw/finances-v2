/**
 * An in-memory backend for the endpoints the pages may use. It answers in the shapes the hledger
 * backend promises, keeps what is saved, and treats anything it doesn't know as a mistake to
 * report. One save is one change, an account's id is its full name in hledger, and an update says
 * what an account holds from a day on, whatever came before.
 */

export type Kind = 'checking' | 'savings' | 'credit_card' | 'loan' | 'investments' | 'other';

export interface Total {
	value: string | null;
	missing: string[];
}

export interface Asset {
	symbol: string;
	name: string | null;
	price: string | null;
	price_date: string | null;
	held: boolean;
}

export interface Holding {
	asset: string;
	quantity: string;
	price: string | null;
	price_date: string | null;
	value: string | null;
}

export interface Account {
	id: string;
	name: string;
	bank: string | null;
	last4: string | null;
	kind: Kind;
	everyday: boolean;
	closed: string | null;
	updated: string | null;
	budget_under: string | null;
	total: Total;
	holdings: Holding[];
	bank_says: BankSays | null;
	bank_problem: { message: string; url: string | null } | null;
}

/** What the bank of an account says it holds, and whether the books disagree. */
export interface BankSays {
	balance: { asset: string; quantity: string };
	date: string;
	differs: boolean;
}

export type Body = Record<string, unknown>;

interface StoredAsset {
	symbol: string;
	name: string | null;
	prices: { date: string; price: string }[];
}

/** A transaction, as one asset of one account sees it: what it leaves there, or what it adds. */
interface StoredEntry {
	id: string;
	date: string;
	description: string;
	asset: string;
	amount: string;
	isUpdate: boolean;
}

interface AccountFields {
	name: string;
	bank: string | null;
	last4: string | null;
	kind: Kind;
	everyday: boolean;
	closed: string | null;
	/** The category it is shown under in the budget, if it isn't on its own line. */
	budget_under: string | null;
}

export class StoredAccount implements AccountFields {
	name = '';
	bank: string | null = null;
	last4: string | null = null;
	kind: Kind = 'checking';
	everyday = true;
	closed: string | null = null;
	budget_under: string | null = null;
	entries: StoredEntry[] = [];

	constructor(fields: Partial<AccountFields>, entries: StoredEntry[] = []) {
		this.everyday = isEveryday(fields.kind ?? 'checking');
		Object.assign(this, fields);
		this.entries = entries.map((entry) => ({ ...entry }));
	}

	get id(): string {
		const root = this.kind === 'credit_card' || this.kind === 'loan' ? 'Liabilities' : 'Assets';
		return [root, this.bank, this.name].filter((part) => part !== null).join(':');
	}
}

/** What an account holds from a day on, and optionally what that entry says. */
export type Entry = [date: string, quantity: string, description?: string];

interface Change {
	id: string;
	at: string;
	message: string;
	/** What changed in the files, as `diffOf` writes it. */
	diff: string;
	/** Why it can't be undone, if it can't. */
	refusal?: string;
	/** The id of the change it undid. Undoing an undo brings that change back. */
	undoes?: string;
	/** The books before it, for a change that was made here. */
	before?: Books;
}

interface Books {
	main: string | null;
	assets: StoredAsset[];
	accounts: StoredAccount[];
}

/** A write as the page sent it, without the parts that say nothing: see `tidy`. */
export interface Write {
	method: string;
	/** With its query as people read it, such as `/api/account?id=Assets:Ally Bank:Checking`. */
	path: string;
	body: Body;
}

export interface Answer {
	status: number;
	body?: unknown;
}

/** What answers a request. Null leaves it to the next route that fits. */
export type Route = [
	method: string,
	path: RegExp,
	handle: (query: URLSearchParams, body: Body, id: string) => Answer | null
];

interface Failure {
	method: string;
	path: RegExp;
	answer: Answer;
	once: boolean;
}

const ONE = 10n ** 18n;
const KINDS: Kind[] = ['checking', 'savings', 'credit_card', 'loan', 'investments', 'other'];
export const STALE = 'This changed since you opened it.';

export class Refusal extends Error {
	constructor(
		readonly status: number,
		readonly detail: string,
		/** What else the answer has. */
		readonly more: object = {}
	) {
		super(detail);
	}
}

function isEveryday(kind: Kind): boolean {
	return kind === 'checking' || kind === 'savings' || kind === 'credit_card';
}

export function parseDecimal(text: string): bigint {
	const [whole = '0', fraction = ''] = text.replace('-', '').split('.');
	const size = BigInt(whole) * ONE + BigInt(fraction.padEnd(18, '0'));
	return text.startsWith('-') ? -size : size;
}

export function printDecimal(value: bigint): string {
	const size = value < 0n ? -value : value;
	const fraction = (size % ONE).toString().padStart(18, '0').replace(/0+$/, '');
	const sign = value < 0n ? '-' : '';
	return `${sign}${size / ONE}${fraction ? `.${fraction}` : ''}`;
}

function multiply(left: bigint, right: bigint): bigint {
	const product = left * right;
	const size = product < 0n ? -product : product;
	const rounded = (size + ONE / 2n) / ONE;
	return product < 0n ? -rounded : rounded;
}

export function decimal(body: Body, field: string): string {
	const raw = body[field];
	if (typeof raw !== 'string' || !/^-?\d+(\.\d{1,18})?$/.test(raw)) {
		throw new Refusal(422, `${field} must be an exact decimal string`);
	}
	return printDecimal(parseDecimal(raw));
}

export function text(body: Body, field: string): string | null {
	const raw = body[field];
	if (raw === undefined || raw === null) return null;
	if (typeof raw !== 'string') throw new Refusal(422, `${field} must be a string`);
	return raw.trim() || null;
}

export function required(body: Body, field: string): string {
	const value = text(body, field);
	if (value === null) throw new Refusal(422, `${field} must not be blank`);
	return value;
}

/** A name, bank or last digits, which must not break the line they are stored on. */
export function storable(value: string | null, field: string): string | null {
	const forbidden = { name: /[\n;:]| {2}/, bank: /[\n;:,]| {2}/, last4: /[\n;,]| {2}/ }[field];
	if (value !== null && forbidden?.test(value)) {
		throw new Refusal(422, `The ${field} has a character that isn't allowed`);
	}
	return value;
}

export function day(body: Body, field: string): string {
	const raw = body[field];
	if (typeof raw !== 'string' || !/^\d{4}-\d\d-\d\d$/.test(raw)) {
		throw new Refusal(422, `${field} must be a date`);
	}
	return raw;
}

export function only(body: Body, known: string[]): void {
	for (const key of Object.keys(body)) {
		if (!known.includes(key)) throw new Refusal(422, `${key} is not known here`);
	}
}

/** What changed in one file, as git writes it. Several files follow each other. */
export function diffOf(
	file: string,
	{
		removed = [],
		added = [],
		isNew = false
	}: { removed?: string[]; added?: string[]; isNew?: boolean }
): string {
	const around = isNew ? [] : ['; A line that stays'];
	const size = (lines: string[]) => lines.length + 2 * around.length;
	return [
		`diff --git a/${file} b/${file}`,
		...(isNew
			? ['new file mode 100644', 'index 0000000..3b18e51']
			: ['index 3b18e51..a0423f9 100644']),
		isNew ? '--- /dev/null' : `--- a/${file}`,
		`+++ b/${file}`,
		`@@ -${isNew ? '0,0' : `7,${size(removed)}`} +${isNew ? 1 : 7},${size(added)} @@`,
		...around.map((line) => ` ${line}`),
		...removed.map((line) => `-${line}`),
		...added.map((line) => `+${line}`),
		...around.map((line) => ` ${line}`),
		''
	].join('\n');
}

export function utc(when: Date | number): string {
	return new Date(when).toISOString().replace(/\.\d+Z$/, 'Z');
}

/** Today in the time zone of the server, which here is that of the browser. */
export function today(): string {
	const now = new Date();
	const parts = [now.getFullYear(), now.getMonth() + 1, now.getDate()];
	return parts.map((part) => String(part).padStart(2, '0')).join('-');
}

/** A path with its query as people read it, in one order. */
function readable({ pathname, searchParams }: URL): string {
	const query = [...searchParams].map(([key, value]) => `${key}=${value}`).sort();
	return decodeURIComponent(pathname) + (query.length > 0 ? `?${query.join('&')}` : '');
}

export function compare(a: string, b: string): number {
	return a < b ? -1 : a > b ? 1 : 0;
}

const ignoringCase = (a: string, b: string) => compare(a.toLowerCase(), b.toLowerCase());

export class FakeBackend {
	main: string | null = null;
	assets: StoredAsset[] = [];
	accounts: StoredAccount[] = [];
	/** The server's day, for a test in which that isn't the browser's. */
	serverDay: string | null = null;
	/** Every change to the books, newest first. */
	changes: Change[] = [
		{
			id: 'c0',
			at: '2026-01-01T12:00:00Z',
			message: 'New books',
			diff: diffOf('accounts.journal', { added: ['; Accounts'], isNew: true })
		}
	];
	/** hledger's message, when the books were edited by hand and don't pass its check. */
	problem: string | null = null;

	/** Every read, for the few promises about what must be asked for. */
	reads: string[] = [];
	/** Every write that was sent, and those that were carried out. */
	sent: Write[] = [];
	saved: Write[] = [];
	/** Requests no page should make. Checked after every test. */
	mistakes: string[] = [];
	offline = false;
	/** Goes offline as soon as the next write is carried out. */
	offlineAfterSave = false;
	/** What a bank says about an account, which the fake for banks knows. */
	bankSays: (account: StoredAccount) => BankSays | null = () => null;
	/** Why it may not be as its bank has it. */
	bankProblem: (account: StoredAccount) => Account['bank_problem'] = () => null;

	/** Loses the answer to the next write that is carried out, as when the connection breaks. */
	losesAnswer = false;
	/** How many requests are waiting for an answer. */
	pending = 0;

	/** Requests waiting for `answerByHand`, or null when they are answered as they come. */
	private waiting: { request: string; release: () => void }[] | null = null;
	private failures: Failure[] = [];
	private held: { method: string; path: RegExp; released: Promise<void> }[] = [];
	private lastId = 0;

	// Setting up a scenario

	addAsset(symbol: string, name: string | null = null): StoredAsset {
		const asset: StoredAsset = { symbol, name, prices: [] };
		this.assets.push(asset);
		return asset;
	}

	/** Adds US Dollar and makes it the main asset. */
	addDollar(): StoredAsset {
		this.main = 'USD';
		return this.addAsset('USD', 'US Dollar');
	}

	addPrice(asset: StoredAsset, price: string, date: string): void {
		asset.prices.push({ date, price });
	}

	/** Adds an account, with what it holds. Each entry is an update. */
	addAccount(
		fields: Partial<AccountFields> & { name: string },
		holdings: [StoredAsset, ...Entry[]][] = []
	): StoredAccount {
		const account = new StoredAccount(fields);
		this.accounts.push(account);
		for (const [asset, ...entries] of holdings) {
			for (const [date, amount, description = 'Update'] of entries) {
				this.addEntry(account, asset, { date, amount, description, isUpdate: true });
			}
		}
		return account;
	}

	/** Adds an ordinary transaction, which changes what an account holds by an amount. */
	addTransaction(
		account: StoredAccount,
		asset: StoredAsset,
		[date, amount, description]: [date: string, change: string, description: string]
	): StoredEntry {
		return this.addEntry(account, asset, { date, amount, description, isUpdate: false });
	}

	/** Makes an account hold what its bank says, as a sync does. */
	settle(account: StoredAccount, symbol: string, amount: string): void {
		const asset = this.assets.find((one) => one.symbol === symbol);
		if (asset && this.quantityOf(account, asset) !== amount) {
			const how = { description: 'From the bank', isUpdate: true };
			this.addEntry(account, asset, { date: today(), amount, ...how });
		}
	}

	private addEntry(
		account: StoredAccount,
		asset: StoredAsset,
		fields: Omit<StoredEntry, 'id' | 'asset'>
	): StoredEntry {
		const entry = { id: this.nextId('e'), asset: asset.symbol, ...fields };
		account.entries.push(entry);
		return entry;
	}

	private nextId(prefix: string): string {
		return `${prefix}${++this.lastId}`;
	}

	/** Adds a change to the history, as the newest. */
	addChange(change: Omit<Change, 'id' | 'before'>): Change {
		const added = { id: this.nextId('c'), ...change };
		this.changes.unshift(added);
		return added;
	}

	/** Answers the next matching request with an error, without doing what it asks. */
	failNext(method: string, path: RegExp, detail: unknown, status = 500): void {
		this.failures.push({ method, path, answer: { status, body: { detail } }, once: true });
	}

	/** Answers every matching request with an error, until the returned function is called. */
	failAll(method: string, path: RegExp, detail: unknown, status = 500): () => void {
		const failure = { method, path, answer: { status, body: { detail } }, once: false };
		this.failures.push(failure);
		return () => {
			this.failures = this.failures.filter((other) => other !== failure);
		};
	}

	/** Keeps matching requests waiting until the returned function is called. */
	hold(method: string, path: RegExp): () => void {
		let release = () => {};
		const released = new Promise<void>((resolve) => (release = resolve));
		this.held.push({ method, path, released });
		return release;
	}

	/** Lets new requests through again, while those that `hold` keeps waiting go on waiting. */
	holdNoMore(): void {
		this.held = [];
	}

	/** Answers nothing until told to. `answer` answers what was asked for so far, and says what. */
	answerByHand(): { answer: () => string[]; stop: () => void } {
		this.waiting = [];
		const answer = () => {
			const answered = this.waiting?.splice(0) ?? [];
			for (const { release } of answered) release();
			return answered.map(({ request }) => request);
		};
		const stop = () => {
			answer();
			this.waiting = null;
		};
		return { answer, stop };
	}

	accountCalled(name: string): StoredAccount | undefined {
		return this.accounts.find((account) => account.name === name);
	}

	quantityOf(account: StoredAccount, asset: StoredAsset): string | undefined {
		return this.running(account, asset.symbol).at(-1)?.balance;
	}

	/** Every price an asset ever had, in the order they were recorded. */
	pricesOf(symbol: string): string[] {
		return this.assets.find((asset) => asset.symbol === symbol)?.prices.map((p) => p.price) ?? [];
	}

	/** An entry as it is in the files. */
	textOf(id: string): string {
		return this.entry(id).text;
	}

	/** Answers more requests, before the routes that are there already get to see them. */
	serve(routes: Route[]): void {
		this.routes.unshift(...routes);
	}

	// Answering

	fetch = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
		this.pending++;
		try {
			return await this.respond(input, init);
		} finally {
			this.pending--;
		}
	};

	private async respond(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
		const request = new Request(input, init);
		const url = new URL(request.url);
		const method = request.method;
		const path = readable(url);
		const raw = await request.text();
		const body = raw ? (JSON.parse(raw) as Body) : {};
		if (raw && !request.headers.get('content-type')?.startsWith('application/json')) {
			this.mistakes.push(`${method} ${path} isn't sent as JSON`);
		}
		const write = { method, path, body: this.tidy(body) };
		// The page asks the first again and again by itself, and the second only asks how hledger
		// reads a text.
		const isRead =
			method === 'GET' ||
			['/api/connections/plaid/links/finish', '/api/entries/read'].includes(path);
		if (isRead) this.reads.push(path);
		else this.sent.push(write);

		await new Promise((resolve) => setTimeout(resolve, 0));
		for (const held of this.held) {
			if (held.method === method && held.path.test(path)) await held.released;
		}
		if (this.waiting) {
			const waiting = `${method} ${path}`;
			await new Promise<void>((release) => this.waiting!.push({ request: waiting, release }));
		}
		if (request.signal.aborted) throw new DOMException('Aborted', 'AbortError');
		if (this.offline) throw new TypeError('Failed to fetch');

		const answer = this.answer(method, path, url, body);
		if (!isRead && answer.status < 300) {
			this.saved.push(write);
			this.offline = this.offlineAfterSave;
			if (this.losesAnswer) {
				this.losesAnswer = false;
				throw new TypeError('Failed to fetch');
			}
		}
		if (answer.status === 204) return new Response(null, { status: 204 });
		return new Response(JSON.stringify(answer.body), {
			status: answer.status,
			headers: { 'content-type': 'application/json' }
		});
	}

	/**
	 * Drops what a page may send or leave out as it likes: empty optional fields, and a longer name
	 * that is the same as the short one. Writes amounts in one way, except a zero with a minus sign.
	 */
	private tidy(body: Body): Body {
		const tidied: Body = {};
		for (const [key, value] of Object.entries(body)) {
			if (value === null || value === '') continue;
			if (key === 'asset_name' && value === body.asset) continue;
			const isPlain =
				(key === 'quantity' || key === 'price') &&
				typeof value === 'string' &&
				/^(?!-0+(\.0*)?$)-?\d+(\.\d{1,18})?$/.test(value);
			tidied[key] = isPlain ? printDecimal(parseDecimal(value)) : value;
		}
		return tidied;
	}

	private answer(method: string, path: string, url: URL, body: Body): Answer {
		const failing = this.failures.find((f) => f.method === method && f.path.test(path));
		if (failing) {
			if (failing.once) this.failures.splice(this.failures.indexOf(failing), 1);
			return failing.answer;
		}
		try {
			for (const [verb, pattern, handle] of this.routes) {
				const match = method === verb && pattern.exec(url.pathname);
				if (!match) continue;
				const answer = handle(url.searchParams, body, decodeURIComponent(match[1] ?? ''));
				if (answer) return answer;
			}
		} catch (refusal) {
			if (!(refusal instanceof Refusal)) throw refusal;
			return { status: refusal.status, body: { detail: refusal.detail, ...refusal.more } };
		}
		this.mistakes.push(`${method} ${path}`);
		return { status: 404, body: { detail: 'Not Found' } };
	}

	private routes: Route[] = [
		[
			'GET',
			/^\/api\/health$/,
			() => ({ status: 200, body: { status: 'ok', version: '0.1.0', hledger: '2.0.2' } })
		],
		['GET', /^\/api\/book$/, () => ({ status: 200, body: this.book() })],
		[
			'PUT',
			/^\/api\/book\/main$/,
			(_, body) => {
				only(body, ['symbol', 'name']);
				const typed = required(body, 'symbol');
				const symbol = this.known(typed)?.symbol ?? typed.toUpperCase();
				if (this.main !== null) throw new Refusal(409, `${this.main} is already the main asset`);
				return this.write(`Make ${symbol} the main asset`, () => {
					this.declare(symbol, text(body, 'name'));
					this.main = symbol;
					return { status: 200, body: this.book() };
				});
			}
		],
		['GET', /^\/api\/accounts$/, () => ({ status: 200, body: this.overview() })],
		['GET', /^\/api\/account$/, (query) => ({ status: 200, body: this.out(this.account(query)) })],
		[
			'POST',
			/^\/api\/accounts$/,
			(_, body) => {
				only(body, ['name', 'bank', 'last4', 'kind']);
				if (!KINDS.includes(body.kind as Kind)) throw new Refusal(422, 'kind is not known');
				const account = new StoredAccount({
					name: storable(required(body, 'name'), 'name')!,
					bank: storable(text(body, 'bank'), 'bank'),
					last4: storable(text(body, 'last4'), 'last4'),
					kind: body.kind as Kind
				});
				this.expectFree(account);
				return this.write(`Add ${account.name}`, () => {
					this.accounts.push(account);
					return { status: 201, body: this.out(account) };
				});
			}
		],
		[
			'PATCH',
			/^\/api\/account$/,
			(query, body) => {
				only(body, ['name', 'bank', 'last4', 'everyday', 'closed', 'budget_under']);
				const account = this.account(query);
				const { name, bank, last4, kind, everyday, closed, budget_under } = account;
				const kept = { name, bank, last4, kind, everyday, closed, budget_under };
				const changed = new StoredAccount(kept);
				if ('name' in body) changed.name = storable(required(body, 'name'), 'name')!;
				if ('bank' in body) changed.bank = storable(text(body, 'bank'), 'bank');
				if ('last4' in body) changed.last4 = storable(text(body, 'last4'), 'last4');
				if ('closed' in body) changed.closed = body.closed === null ? null : day(body, 'closed');
				if ('everyday' in body) {
					if (typeof body.everyday !== 'boolean') {
						throw new Refusal(422, 'everyday must be true or false');
					}
					changed.everyday = body.everyday;
				}
				if ('budget_under' in body) changed.budget_under = text(body, 'budget_under');
				if (
					body.budget_under &&
					(changed.everyday || !/^(Income|Expenses):/.test(changed.budget_under!))
				) {
					throw new Refusal(422, `${changed.name} can't be shown there`);
				}
				this.expectFree(changed, account);
				return this.write(`Change ${account.name}`, () => {
					const { entries } = account;
					Object.assign(account, changed, { entries });
					return { status: 200, body: this.out(account) };
				});
			}
		],
		[
			'POST',
			/^\/api\/account\/updates$/,
			(query, body) => {
				only(body, ['asset', 'asset_name', 'quantity', 'price', 'date', 'note']);
				return this.update(this.account(query), body);
			}
		],
		[
			'GET',
			/^\/api\/account\/register$/,
			(query) => {
				const account = this.account(query);
				const asset = query.get('asset');
				if (!asset) throw new Refusal(422, 'asset must be given');
				const entries = this.running(account, asset)
					.map(({ entry: { id, date, description, isUpdate }, change, balance }) => ({
						...{ id, date, description, change, balance },
						is_update: isUpdate
					}))
					.reverse();
				const { page, next } = this.page(entries, query, 100);
				return { status: 200, body: { entries: page, next } };
			}
		],
		[
			'GET',
			/^\/api\/entries\/([^/]+)$/,
			(_, __, id) => ({
				status: 200,
				body: { id, text: this.textOf(id), file: '2026.journal', line: 12 }
			})
		],
		[
			'DELETE',
			/^\/api\/entries\/([^/]+)$/,
			(_, body, id) => {
				only(body, ['expected']);
				const { account, entry, text: current } = this.entry(id);
				if (typeof body.expected !== 'string') throw new Refusal(422, 'expected must be given');
				if (body.expected !== current) throw new Refusal(409, STALE);
				return this.write(`Delete ${entry.description}`, () => {
					account.entries.splice(account.entries.indexOf(entry), 1);
					return { status: 204 };
				});
			}
		],
		[
			'GET',
			/^\/api\/history$/,
			(query) => {
				const first = this.changes.at(-1);
				const changes = this.changes.map((change) => {
					const { id, at, message, diff } = change;
					const undone = this.isUndone(change);
					return { id, at, message, diff, undone, can_undo: change !== first && !undone };
				});
				const { page, next } = this.page(changes, query, 50);
				return { status: 200, body: { changes: page, next } };
			}
		],
		[
			'POST',
			/^\/api\/history\/([^/]+)\/undo$/,
			(_, __, id) => {
				const change = this.changes.find((c) => c.id === id);
				if (!change) throw new Refusal(404, 'There is no such change');
				if (change === this.changes.at(-1)) {
					throw new Refusal(409, "The first entry can't be undone");
				}
				if (this.isUndone(change)) throw new Refusal(409, 'This was undone already');
				const isBuiltOn = change.before !== undefined && change !== this.changes[0];
				const refusal = change.refusal ?? (isBuiltOn && 'A later change builds on this one');
				if (refusal) throw new Refusal(409, refusal);
				const [, verb, what] = /^(Undo|Redo): (.*)$/.exec(change.message) ?? [];
				const message = `${verb === 'Undo' ? 'Redo' : 'Undo'}: ${what ?? change.message}`;
				const undo = () => {
					if (change.before) Object.assign(this, change.before);
					return { status: 204 };
				};
				return this.write(message, undo, id);
			}
		]
	];

	/** Changes the books, as one entry in the history, unless they have a problem already. */
	write(message: string, change: () => Answer, undoes?: string): Answer {
		if (this.problem !== null) throw new Refusal(422, this.problem);
		const before = {
			main: this.main,
			assets: this.assets.map((asset) => ({ ...asset, prices: [...asset.prices] })),
			accounts: this.accounts.map((account) => new StoredAccount({ ...account }, account.entries))
		};
		const answer = change();
		const id = this.nextId('c');
		const diff = diffOf('2026.journal', { added: [`; Change ${id}`] });
		this.changes.unshift({ id, at: utc(Date.now()), message, diff, undoes, before });
		return answer;
	}

	private isUndone(change: Change): boolean {
		return this.changes.some((other) => other.undoes === change.id && !this.isUndone(other));
	}

	/** The part of a list that was asked for, and where the next one starts. */
	page<T extends { id: string }>(items: T[], query: URLSearchParams, size: number) {
		const before = query.get('before');
		const start =
			before === null ? 0 : items.findIndex((item) => `after-${item.id}` === before) + 1;
		if (before !== null && start === 0) throw new Refusal(422, 'before is not known');
		const end = start + Number(query.get('limit') ?? size);
		const page = items.slice(start, end);
		return { page, next: end < items.length ? `after-${page.at(-1)!.id}` : null };
	}

	/** The asset with this code, however it is typed. */
	private known(code: string): StoredAsset | undefined {
		const isSame = (asset: StoredAsset) => asset.symbol.toLowerCase() === code.toLowerCase();
		return this.assets.find((asset) => asset.symbol === code) ?? this.assets.find(isSame);
	}

	private declare(symbol: string, name: string | null): StoredAsset {
		const asset = this.assets.find((a) => a.symbol === symbol) ?? this.addAsset(symbol);
		if (name !== null && name !== symbol) asset.name ??= name;
		return asset;
	}

	private account(query: URLSearchParams): StoredAccount {
		const id = query.get('id');
		const account = this.accounts.find((a) => a.id === id);
		if (!account) throw new Refusal(404, `There is no account called ${id}`);
		return account;
	}

	private expectFree(account: StoredAccount, except?: StoredAccount): void {
		if (
			this.accounts.some((other) => other !== except && ignoringCase(other.id, account.id) === 0)
		) {
			const where = account.bank === null ? '' : ` at ${account.bank}`;
			throw new Refusal(409, `There is already an account called ${account.name}${where}`);
		}
	}

	private entry(id: string): { account: StoredAccount; entry: StoredEntry; text: string } {
		for (const account of this.accounts) {
			const entry = account.entries.find((e) => e.id === id);
			if (!entry) continue;
			const { date, description, amount, asset, isUpdate } = entry;
			const text = [
				`${date} ${description}  ; id:${id}`,
				`    ${account.id}  ${isUpdate ? '= ' : ''}${amount} ${asset}`,
				`    ${isUpdate ? 'Equity:Unexplained changes' : 'Expenses:Other'}`
			].join('\n');
			return { account, entry, text };
		}
		throw new Refusal(404, 'There is no such entry');
	}

	private update(account: StoredAccount, body: Body): Answer {
		if (account.closed !== null) throw new Refusal(409, `${account.name} is archived`);
		const symbol = required(body, 'asset');
		const date = day(body, 'date');
		if (date > today()) throw new Refusal(422, 'date must not be in the future');
		const quantity = body.quantity === undefined ? null : decimal(body, 'quantity');
		const price = body.price === undefined ? null : decimal(body, 'price');
		if (quantity === null && price === null) throw new Refusal(422, 'There is nothing to record');
		if (price?.startsWith('-')) throw new Refusal(422, 'price must not be negative');
		if (price !== null && (this.main === null || this.main === symbol)) {
			throw new Refusal(422, `${symbol} can't have a price`);
		}
		return this.write(`Update ${account.name}`, () => {
			const asset = this.declare(symbol, text(body, 'asset_name'));
			let newer = false;
			if (quantity !== null) {
				newer ||= this.running(account, symbol).some(({ entry }) => entry.date > date);
				const description = text(body, 'note') ?? 'Update';
				this.addEntry(account, asset, { date, amount: quantity, description, isUpdate: true });
			}
			if (price !== null) {
				newer ||= asset.prices.some((other) => other.date > date);
				this.addPrice(asset, price, date);
			}
			return { status: 200, body: { account: this.out(account), newer } };
		});
	}

	/** What happened to one asset in an account until today, oldest first. */
	private running(account: StoredAccount, asset: string) {
		let balance = 0n;
		return account.entries
			.filter((entry) => entry.asset === asset && entry.date <= today())
			.map((entry, order) => ({ entry, order }))
			.sort((a, b) => compare(a.entry.date, b.entry.date) || a.order - b.order)
			.map(({ entry }) => {
				const amount = parseDecimal(entry.amount);
				const change = entry.isUpdate ? amount - balance : amount;
				balance += change;
				return { entry, change: printDecimal(change), balance: printDecimal(balance) };
			});
	}

	private latestPrice(asset: StoredAsset): { date: string; price: string } | undefined {
		if (this.main === null || asset.symbol === this.main) return undefined;
		return asset.prices
			.filter(({ date }) => date <= today())
			.reduce<{ date: string; price: string } | undefined>(
				(latest, price) => (latest && latest.date > price.date ? latest : price),
				undefined
			);
	}

	/** The value of a quantity: of nothing it is zero, even without a price. */
	private valueOf(asset: StoredAsset, quantity: string): string | null {
		if (this.main === null) return null;
		if (asset.symbol === this.main || quantity === '0') return quantity;
		const price = this.latestPrice(asset)?.price;
		if (price === undefined) return null;
		return printDecimal(multiply(parseDecimal(quantity), parseDecimal(price)));
	}

	private holdings(account: StoredAccount): Holding[] {
		return this.assets
			.filter((asset) => this.running(account, asset.symbol).length > 0)
			.sort((a, b) => ignoringCase(a.name ?? a.symbol, b.name ?? b.symbol))
			.map((asset) => {
				const quantity = this.quantityOf(account, asset)!;
				const price = this.latestPrice(asset);
				return {
					asset: asset.symbol,
					quantity,
					price: price?.price ?? null,
					price_date: price?.date ?? null,
					value: this.valueOf(asset, quantity)
				};
			});
	}

	private total(holdings: Holding[]): Total {
		const isMissing = (holding: Holding) => holding.quantity !== '0' && holding.value === null;
		const missing = [...new Set(holdings.filter(isMissing).map((h) => h.asset))].sort(compare);
		const values = holdings.flatMap((holding) => holding.value ?? []);
		const isKnown = this.main !== null && (values.length > 0 || missing.length === 0);
		const sum = values.reduce((total, value) => total + parseDecimal(value), 0n);
		return { value: isKnown ? printDecimal(sum) : null, missing };
	}

	private out(account: StoredAccount): Account {
		const { id, name, bank, last4, kind, everyday, closed, budget_under } = account;
		const holdings = this.holdings(account);
		const dates = [
			...account.entries.map((entry) => entry.date).filter((date) => date <= today()),
			...holdings.flatMap((holding) => holding.price_date ?? [])
		];
		return {
			...{ id, name, bank, last4, kind, everyday, closed, budget_under, holdings },
			updated: dates.sort(compare).at(-1) ?? null,
			total: this.total(holdings),
			bank_says: this.bankSays(account),
			bank_problem: this.bankProblem(account)
		};
	}

	private book() {
		const accounts = this.accounts.map((account) => this.out(account));
		const banks = this.accounts.flatMap((account) => account.bank ?? []);
		return {
			main: this.main,
			assets: this.assets.map((asset): Asset => {
				const price = this.latestPrice(asset);
				const { symbol, name } = asset;
				const held = accounts.some(({ holdings }) =>
					holdings.some((h) => h.asset === symbol && h.quantity !== '0')
				);
				return { symbol, name, price: price?.price ?? null, price_date: price?.date ?? null, held };
			}),
			banks: [...new Set(banks)].sort(ignoringCase),
			problem: this.problem,
			today: this.serverDay ?? today()
		};
	}

	private overview() {
		const accounts = this.accounts
			.map((account) => this.out(account))
			.sort((a, b) => compare(a.name, b.name) || compare(a.id, b.id));
		const open = accounts.filter((account) => account.closed === null);
		const totalOf = (some: Account[]) => this.total(some.flatMap((account) => account.holdings));
		const banks = [...new Set(open.map((account) => account.bank))].sort((a, b) =>
			a === null ? 1 : b === null ? -1 : ignoringCase(a, b)
		);
		return {
			total: totalOf(open),
			banks: banks.map((bank) => ({
				bank,
				total: totalOf(open.filter((account) => account.bank === bank))
			})),
			accounts,
			assets: this.byAsset(open)
		};
	}

	private byAsset(open: Account[]) {
		const size = (value: string | null) => (value === null ? null : parseDecimal(value));
		return this.assets
			.flatMap((asset) => {
				const accounts = open.flatMap(({ id, holdings }) =>
					holdings
						.filter((h) => h.asset === asset.symbol && h.quantity !== '0')
						.map(({ quantity, value }) => ({ id, quantity, value }))
				);
				if (accounts.length === 0) return [];
				const quantity = printDecimal(
					accounts.reduce((sum, account) => sum + parseDecimal(account.quantity), 0n)
				);
				const price = this.latestPrice(asset);
				return {
					asset: asset.symbol,
					quantity,
					price: price?.price ?? null,
					price_date: price?.date ?? null,
					value: this.valueOf(asset, quantity),
					accounts
				};
			})
			.sort((a, b) => {
				const [left, right] = [size(a.value), size(b.value)];
				if (left === null || right === null) {
					return Number(left === null) - Number(right === null) || compare(a.asset, b.asset);
				}
				return left < right ? 1 : left > right ? -1 : compare(a.asset, b.asset);
			});
	}
}
