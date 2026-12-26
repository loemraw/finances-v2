import type { components } from '$lib/api/schema';

/**
 * An in-memory backend for the endpoints the accounts pages may use. It answers in the shapes of
 * `schema.ts`, keeps what is saved, and treats anything it doesn't know as a mistake to report.
 */

type Schemas = components['schemas'];
export type Asset = Schemas['AssetOut'];
type Rate = Schemas['AssetRateOut'];
type Snapshot = Schemas['HoldingSnapshotOut'];
type Body = Record<string, unknown>;

interface StoredHolding {
	id: number;
	asset: Asset;
	snapshots: Snapshot[];
}

export interface StoredAccount {
	id: number;
	name: string;
	institution_name: string | null;
	mask: string | null;
	notes: string | null;
	status: 'active' | 'archived';
	source: string;
	hasAllocationRules: boolean;
	holdings: StoredHolding[];
}

/** One recorded quantity: when, how much, and optionally a note. */
export type Entry = [asOf: string, quantity: string, note?: string];

/** A write as the page sent it, without the parts that say nothing: see `tidy`. */
export interface Write {
	method: string;
	path: string;
	body: Body;
}

interface Answer {
	status: number;
	body?: unknown;
}

interface Failure {
	method: string;
	path: RegExp;
	answer: Answer;
}

const CREATED = '2026-01-01T12:00:00Z';
const ONE = 10n ** 18n;

class Refusal extends Error {
	constructor(
		readonly status: number,
		readonly detail: unknown
	) {
		super(String(detail));
	}
}

function invalid(field: string, message: string): Refusal {
	return new Refusal(422, [
		{ type: 'value_error', loc: ['body', field], msg: `Value error, ${message}`, input: null }
	]);
}

function parseDecimal(text: string): bigint {
	const [whole = '0', fraction = ''] = text.replace('-', '').split('.');
	const size = BigInt(whole) * ONE + BigInt(fraction.padEnd(18, '0'));
	return text.startsWith('-') ? -size : size;
}

function printDecimal(value: bigint): string {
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

function decimal(body: Body, field: string): string {
	const raw = body[field];
	if (typeof raw !== 'string' || !/^-?\d+(\.\d{1,18})?$/.test(raw.trim())) {
		throw invalid(field, `Invalid decimal ${field}: ${JSON.stringify(raw)}`);
	}
	return printDecimal(parseDecimal(raw.trim()));
}

function text(body: Body, field: string): string | null {
	const raw = body[field];
	if (raw === undefined || raw === null) return null;
	if (typeof raw !== 'string') throw invalid(field, `${field} must be a string`);
	return raw.trim() || null;
}

function requiredName(body: Body): string {
	const name = text(body, 'name');
	if (name === null) throw invalid('name', 'name must not be blank');
	if (name.length > 120) throw invalid('name', 'name must be at most 120 characters');
	return name;
}

export function utc(when: Date | number): string {
	return new Date(when).toISOString().replace(/\.\d+Z$/, 'Z');
}

function asOf(body: Body): string {
	const raw = body.as_of;
	if (raw === undefined || raw === null) return utc(Date.now());
	if (typeof raw !== 'string' || !/T.*(Z|[+-]\d\d:\d\d)$/.test(raw)) {
		throw invalid('as_of', 'as_of must include a timezone offset or Z');
	}
	return utc(Date.parse(raw));
}

function newestFirst<T extends { as_of: string; id: number }>(entries: T[]): T[] {
	return [...entries].sort((a, b) =>
		a.as_of === b.as_of ? b.id - a.id : a.as_of < b.as_of ? 1 : -1
	);
}

function byText(a: string, b: string): number {
	return a < b ? -1 : a > b ? 1 : 0;
}

export class FakeBackend {
	assets: Asset[] = [];
	rates: Rate[] = [];
	accounts: StoredAccount[] = [];
	mainId: number | null = null;

	/** Paths of every read, for the few promises about what must not be asked for. */
	reads: string[] = [];
	/** Every write that was sent, and those that were carried out. */
	sent: Write[] = [];
	saved: Write[] = [];
	/** Requests no page should make. Checked after every test. */
	mistakes: string[] = [];
	offline = false;
	/** Goes offline as soon as the next write is carried out. */
	offlineAfterSave = false;
	/** How many requests are waiting for an answer. */
	pending = 0;

	/** Requests waiting for `answerByHand`, or null when they are answered as they come. */
	private waiting: { request: string; release: () => void }[] | null = null;
	private failures: Failure[] = [];
	private held: { method: string; path: RegExp; released: Promise<void> }[] = [];
	// Ids of different things never overlap, so using one for another can't go unnoticed.
	private ids = { asset: 1, account: 20, holding: 300, rate: 4000, snapshot: 50000 };

	// Setting up a scenario

	addAsset(name: string, symbol: string | null = null, isUnknown = false): Asset {
		const asset: Asset = {
			id: this.ids.asset++,
			name,
			symbol,
			is_unknown: isUnknown,
			notes: null,
			created_at: CREATED,
			updated_at: CREATED
		};
		this.assets.push(asset);
		return asset;
	}

	/** Adds US Dollar and makes it the main currency. */
	addDollar(): Asset {
		const dollar = this.addAsset('US Dollar', 'USD');
		this.mainId = dollar.id;
		return dollar;
	}

	addRate(asset: Asset, rate: string, at: string, note: string | null = null): Rate {
		if (this.mainId === null) throw new Refusal(422, 'base_asset_id is not configured');
		const added: Rate = {
			id: this.ids.rate++,
			asset_id: asset.id,
			quote_asset_id: this.mainId,
			rate,
			as_of: at,
			source: 'manual',
			note,
			created_at: utc(Date.now())
		};
		this.rates.push(added);
		return added;
	}

	addAccount(
		fields: Partial<Omit<StoredAccount, 'id' | 'holdings'>> & { name: string },
		holdings: [Asset, ...Entry[]][] = []
	): StoredAccount {
		const account: StoredAccount = {
			id: this.ids.account++,
			institution_name: null,
			mask: null,
			notes: null,
			status: 'active',
			source: 'manual',
			hasAllocationRules: false,
			holdings: [],
			...fields
		};
		this.accounts.push(account);
		for (const [asset, ...entries] of holdings) this.addHolding(account, asset, entries);
		return account;
	}

	private addHolding(account: StoredAccount, asset: Asset, entries: Entry[]): StoredHolding {
		const holding: StoredHolding = { id: this.ids.holding++, asset, snapshots: [] };
		account.holdings.push(holding);
		for (const entry of entries) this.addSnapshot(account, holding, entry);
		return holding;
	}

	private addSnapshot(account: StoredAccount, holding: StoredHolding, entry: Entry): Snapshot {
		const snapshot: Snapshot = {
			id: this.ids.snapshot++,
			holding_id: holding.id,
			as_of: entry[0],
			quantity: entry[1],
			note: entry[2] ?? null,
			source: account.source,
			created_at: utc(Date.now())
		};
		holding.snapshots.push(snapshot);
		return snapshot;
	}

	/** Answers the next matching request with an error, without doing what it asks. */
	failNext(method: string, path: RegExp, detail: unknown, status = 500): void {
		this.failures.push({ method, path, answer: { status, body: { detail } } });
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

	quantityOf(account: StoredAccount, asset: Asset): string | undefined {
		const holding = account.holdings.find((h) => h.asset.id === asset.id);
		return holding && (newestFirst(holding.snapshots)[0]?.quantity ?? '0');
	}

	/** Everything ever recorded as this asset's price, oldest first. */
	pricesOf(asset: Asset): string[] {
		const rates = this.rates.filter((rate) => rate.asset_id === asset.id);
		return newestFirst(rates)
			.map((rate) => rate.rate)
			.reverse();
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
		const { pathname, search, searchParams } = new URL(request.url);
		const method = request.method;
		const raw = await request.text();
		const body = raw ? (JSON.parse(raw) as Body) : {};
		const write = { method, path: pathname, body: this.tidy(body) };
		if (method === 'GET') this.reads.push(pathname + search);
		else this.sent.push(write);

		await new Promise((resolve) => setTimeout(resolve, 0));
		for (const { method: heldMethod, path, released } of this.held) {
			if (heldMethod === method && path.test(pathname)) await released;
		}
		if (this.waiting) {
			const request = `${method} ${pathname}${search}`;
			await new Promise<void>((release) => this.waiting!.push({ request, release }));
		}
		if (request.signal.aborted) throw new DOMException('Aborted', 'AbortError');
		if (this.offline) throw new TypeError('Failed to fetch');

		const answer = this.answer(method, pathname, searchParams, body);
		if (method !== 'GET' && answer.status < 300) {
			this.saved.push(write);
			this.offline = this.offlineAfterSave;
		}
		if (answer.status === 204) return new Response(null, { status: 204 });
		return new Response(JSON.stringify(answer.body), {
			status: answer.status,
			headers: { 'content-type': 'application/json' }
		});
	}

	/**
	 * Drops what a page may send or leave out as it likes: a reason, empty optional fields, a time
	 * that is now, and the main currency as what a price is in. Writes the rest in one way, except
	 * a zero with a minus sign.
	 */
	private tidy(body: Body): Body {
		const tidied: Body = {};
		for (const [key, value] of Object.entries(body)) {
			if (key === 'reason' || value === null || value === '') continue;
			if (key === 'quote_asset_id' && value === this.mainId) continue;
			if (key === 'as_of' && typeof value === 'string') {
				if (Math.abs(Date.parse(value) - Date.now()) >= 60_000) {
					tidied[key] = utc(Date.parse(value));
				}
			} else if ((key === 'quantity' || key === 'rate') && typeof value === 'string') {
				const plain = /^(?!-0+(\.0*)?$)-?\d+(\.\d{1,18})?$/.test(value);
				tidied[key] = plain ? printDecimal(parseDecimal(value)) : value;
			} else if (Array.isArray(value)) {
				tidied[key] = value.map((item) => this.tidy(item as Body));
			} else {
				tidied[key] = value;
			}
		}
		return tidied;
	}

	private answer(method: string, path: string, query: URLSearchParams, body: Body): Answer {
		const failing = this.failures.findIndex((f) => f.method === method && f.path.test(path));
		if (failing !== -1) return this.failures.splice(failing, 1)[0]!.answer;
		try {
			for (const [verb, pattern, handle] of this.routes) {
				const match = method === verb && pattern.exec(path);
				if (match) return handle(match.slice(1), query, body);
			}
		} catch (refusal) {
			if (!(refusal instanceof Refusal)) throw refusal;
			return { status: refusal.status, body: { detail: refusal.detail } };
		}
		this.mistakes.push(`${method} ${path}`);
		return { status: 404, body: { detail: 'Not Found' } };
	}

	private routes: [
		string,
		RegExp,
		(ids: string[], query: URLSearchParams, body: Body) => Answer
	][] = [
		['GET', /^\/api\/settings$/, () => ({ status: 200, body: this.settings() })],
		[
			'PUT',
			/^\/api\/settings\/base_asset_id$/,
			(_, __, body) => {
				this.only(body, ['value']);
				if (typeof body.value !== 'string') throw invalid('value', 'value must be a string');
				this.mainId = this.asset(body.value).id;
				return { status: 200, body: this.settings()[0] };
			}
		],
		[
			'GET',
			/^\/api\/assets$/,
			(_, query) => ({
				status: 200,
				body: this.assets
					.filter((a) => !a.is_unknown || query.get('include_unknown') === 'true')
					.sort((a, b) => byText(a.name, b.name))
			})
		],
		[
			'POST',
			/^\/api\/assets$/,
			(_, __, body) => {
				this.only(body, ['name', 'symbol', 'notes']);
				const symbol = this.freeSymbol(body);
				return { status: 201, body: this.addAsset(requiredName(body), symbol) };
			}
		],
		['GET', /^\/api\/assets\/([^/]+)$/, ([id]) => ({ status: 200, body: this.asset(id!) })],
		[
			'PATCH',
			/^\/api\/assets\/([^/]+)$/,
			([id], _, body) => {
				this.only(body, ['name', 'symbol', 'notes']);
				const asset = this.asset(id!);
				if ('symbol' in body) asset.symbol = this.freeSymbol(body, asset);
				if ('name' in body) asset.name = requiredName(body);
				if ('notes' in body) asset.notes = text(body, 'notes');
				return { status: 200, body: asset };
			}
		],
		[
			'DELETE',
			/^\/api\/assets\/([^/]+)\/rates\/([^/]+)$/,
			([id, rateId]) => {
				const asset = this.asset(id!);
				const rates = this.rates.filter((rate) => rate.asset_id === asset.id);
				const rate = this.find(rates, rateId!, `Rate ${rateId} not found for asset ${id}`);
				this.rates.splice(this.rates.indexOf(rate), 1);
				return { status: 204 };
			}
		],
		[
			'GET',
			/^\/api\/assets\/([^/]+)\/rates$/,
			([id], query) => ({
				status: 200,
				body: newestFirst(this.rates.filter((r) => r.asset_id === this.asset(id!).id)).slice(
					0,
					Number(query.get('limit') ?? 100)
				)
			})
		],
		[
			'POST',
			/^\/api\/assets\/([^/]+)\/rates$/,
			([id], _, body) => {
				this.only(body, ['rate', 'quote_asset_id', 'as_of', 'note']);
				const asset = this.asset(id!);
				const rate = decimal(body, 'rate');
				if (rate.startsWith('-')) throw invalid('rate', 'rate must not be negative');
				if (asset.is_unknown || asset.id === this.mainId) {
					throw new Refusal(422, `Asset ${asset.id} cannot have a price`);
				}
				return { status: 201, body: this.addRate(asset, rate, asOf(body), text(body, 'note')) };
			}
		],
		[
			'GET',
			/^\/api\/asset-rates\/latest$/,
			() => {
				const main = this.main();
				return {
					status: 200,
					body: this.assets
						.filter((a) => !a.is_unknown)
						.map((asset) => {
							const isMain = asset.id === main;
							const latest = this.latestRate(asset);
							return {
								asset_id: asset.id,
								quote_asset_id: main,
								rate: isMain ? '1' : (latest?.rate ?? null),
								as_of: isMain ? null : (latest?.as_of ?? null),
								source: isMain ? 'identity' : (latest?.source ?? null),
								is_identity: isMain
							};
						})
				};
			}
		],
		[
			'GET',
			/^\/api\/accounts$/,
			(_, query) => ({
				status: 200,
				body: this.listed(query).map((account) => this.accountOut(account))
			})
		],
		[
			'POST',
			/^\/api\/accounts$/,
			(_, __, body) => {
				this.only(body, ['name', 'institution_name', 'mask', 'notes', 'initial_holdings']);
				const name = requiredName(body);
				const holdings = ((body.initial_holdings ?? []) as Body[]).map((item) => {
					this.only(item, ['asset_id', 'quantity', 'as_of', 'note', 'notes']);
					const entry: Entry = [
						asOf(item),
						decimal(item, 'quantity'),
						text(item, 'note') ?? undefined
					];
					return [this.assetIn(item), entry] satisfies [Asset, Entry];
				});
				const account = this.addAccount(
					{
						name,
						institution_name: text(body, 'institution_name'),
						mask: text(body, 'mask'),
						notes: text(body, 'notes')
					},
					holdings
				);
				return { status: 201, body: this.accountOut(account) };
			}
		],
		[
			'GET',
			/^\/api\/accounts\/valuation$/,
			(_, query) => ({ status: 200, body: this.valuation(query) })
		],
		[
			'GET',
			/^\/api\/accounts\/([^/]+)$/,
			([id]) => ({ status: 200, body: this.accountOut(this.account(id!)) })
		],
		[
			'PATCH',
			/^\/api\/accounts\/([^/]+)$/,
			([id], _, body) => {
				this.only(body, ['name', 'institution_name', 'mask', 'notes', 'status']);
				const account = this.account(id!);
				if (body.status === 'archived' && account.hasAllocationRules) {
					throw new Refusal(409, "Clear the account's allocation rules first");
				}
				if ('name' in body) account.name = requiredName(body);
				if ('institution_name' in body) {
					account.institution_name = text(body, 'institution_name');
				}
				if ('mask' in body) account.mask = text(body, 'mask');
				if ('notes' in body) account.notes = text(body, 'notes');
				if ('status' in body) account.status = body.status as StoredAccount['status'];
				return { status: 200, body: this.accountOut(account) };
			}
		],
		[
			'POST',
			/^\/api\/accounts\/([^/]+)\/holdings$/,
			([id], _, body) => {
				this.only(body, ['asset_id', 'quantity', 'as_of', 'note', 'notes']);
				const account = this.changeable(this.account(id!));
				const asset = this.assetIn(body);
				if (account.holdings.some((h) => h.asset.id === asset.id)) {
					throw new Refusal(409, `Account ${account.id} already holds asset ${asset.id}`);
				}
				const entry: Entry = [
					asOf(body),
					decimal(body, 'quantity'),
					text(body, 'note') ?? undefined
				];
				const holding = this.addHolding(account, asset, [entry]);
				return { status: 201, body: this.holdingOut(account, holding) };
			}
		],
		[
			'GET',
			/^\/api\/accounts\/([^/]+)\/holdings\/([^/]+)\/snapshots$/,
			([id, holdingId], query) => ({
				status: 200,
				body: newestFirst(this.holding(this.account(id!), holdingId!).snapshots).slice(
					0,
					Number(query.get('limit') ?? 100)
				)
			})
		],
		[
			'POST',
			/^\/api\/accounts\/([^/]+)\/holdings\/([^/]+)\/snapshots$/,
			([id, holdingId], _, body) => {
				this.only(body, ['quantity', 'as_of', 'note']);
				const account = this.account(id!);
				const holding = this.holding(account, holdingId!);
				this.changeable(account);
				const entry: Entry = [
					asOf(body),
					decimal(body, 'quantity'),
					text(body, 'note') ?? undefined
				];
				return { status: 201, body: this.addSnapshot(account, holding, entry) };
			}
		],
		[
			'DELETE',
			/^\/api\/accounts\/([^/]+)\/holdings\/([^/]+)\/snapshots\/(\d+)$/,
			([id, holdingId, snapshotId]) => {
				const account = this.account(id!);
				const holding = this.holding(account, holdingId!);
				const index = holding.snapshots.findIndex((s) => s.id === Number(snapshotId));
				if (index === -1) {
					throw new Refusal(404, `Snapshot ${snapshotId} not found for holding ${holdingId}`);
				}
				this.changeable(account);
				holding.snapshots.splice(index, 1);
				return { status: 204 };
			}
		]
	];

	private freeSymbol(body: Body, owner?: Asset): string | null {
		const symbol = text(body, 'symbol')?.toUpperCase() ?? null;
		if (symbol !== null && this.assets.some((a) => a !== owner && a.symbol === symbol)) {
			throw new Refusal(409, `Asset with symbol '${symbol}' already exists`);
		}
		return symbol;
	}

	private only(body: Body, known: string[]): void {
		for (const key of Object.keys(body)) {
			if (key !== 'reason' && !known.includes(key)) {
				throw invalid(key, 'Extra inputs are not permitted');
			}
		}
	}

	private find<T extends { id: number }>(things: T[], id: string, missing: string): T {
		if (!/^\d+$/.test(id)) {
			throw new Refusal(422, [
				{
					type: 'int_parsing',
					loc: ['path', 'id'],
					msg: 'Input should be a valid integer, unable to parse string as an integer',
					input: id
				}
			]);
		}
		const found = things.find((thing) => thing.id === Number(id));
		if (!found) throw new Refusal(404, missing);
		return found;
	}

	private asset(id: string): Asset {
		return this.find(this.assets, id, `Asset ${id} not found`);
	}

	private assetIn(body: Body): Asset {
		if (typeof body.asset_id !== 'number') {
			throw invalid('asset_id', 'asset_id must be an integer');
		}
		return this.asset(String(body.asset_id));
	}

	private account(id: string): StoredAccount {
		return this.find(this.accounts, id, `Account ${id} not found`);
	}

	private holding(account: StoredAccount, id: string): StoredHolding {
		return this.find(account.holdings, id, `Holding ${id} not found for account ${account.id}`);
	}

	private changeable(account: StoredAccount): StoredAccount {
		if (account.status !== 'active') {
			throw new Refusal(409, `Account ${account.id} is archived and cannot be modified`);
		}
		if (account.source === 'plaid') {
			throw new Refusal(
				409,
				`Account ${account.id} is connected to Plaid, which keeps its holdings up to date`
			);
		}
		return account;
	}

	private settings(): { key: string; value: string }[] {
		if (this.mainId === null) return [];
		return [{ key: 'base_asset_id', value: String(this.mainId) }];
	}

	private main(): number {
		if (this.mainId === null) {
			throw new Refusal(
				422,
				'base_asset_id is not configured; set it or pass quote_asset_id explicitly'
			);
		}
		return this.mainId;
	}

	private latestRate(asset: Asset): Rate | undefined {
		return newestFirst(this.rates.filter((r) => r.asset_id === asset.id))[0];
	}

	private listed(query: URLSearchParams): StoredAccount[] {
		const archived = query.get('include_archived') === 'true';
		return this.accounts
			.filter((a) => archived || a.status === 'active')
			.sort((a, b) => byText(a.name, b.name) || a.id - b.id);
	}

	private holdingsOf(account: StoredAccount): StoredHolding[] {
		return [...account.holdings].sort((a, b) => byText(a.asset.name, b.asset.name) || a.id - b.id);
	}

	private holdingOut(account: StoredAccount, holding: StoredHolding): Schemas['HoldingOut'] {
		const latest = newestFirst(holding.snapshots)[0];
		return {
			id: holding.id,
			account_id: account.id,
			asset: holding.asset,
			source: account.source,
			quantity: latest?.quantity ?? '0',
			as_of: latest?.as_of ?? null,
			notes: null,
			created_at: CREATED,
			updated_at: CREATED
		};
	}

	private accountOut(account: StoredAccount): Schemas['AccountOut'] {
		return {
			id: account.id,
			name: account.name,
			source: account.source,
			institution_name: account.institution_name,
			mask: account.mask,
			status: account.status,
			archived_at: account.status === 'archived' ? CREATED : null,
			notes: account.notes,
			created_at: CREATED,
			updated_at: CREATED,
			holdings: this.holdingsOf(account).map((holding) => this.holdingOut(account, holding))
		};
	}

	private valued(account: StoredAccount) {
		return this.holdingsOf(account).map((holding) => {
			const { quantity, as_of } = this.holdingOut(account, holding);
			const isMain = holding.asset.id === this.main();
			const latest = this.latestRate(holding.asset);
			const rate = isMain ? '1' : (latest?.rate ?? null);
			const amount = parseDecimal(quantity);
			const value =
				rate !== null ? multiply(amount, parseDecimal(rate)) : amount === 0n ? 0n : null;
			return { holding, as_of, rate, rate_as_of: isMain ? null : (latest?.as_of ?? null), value };
		});
	}

	private summary(accounts: StoredAccount[]) {
		const all = accounts.flatMap((account) => this.valued(account));
		const left = all.filter((h) => h.value === null).map((h) => h.holding.asset);
		const ids = (isUnknown: boolean) =>
			[...new Set(left.filter((a) => a.is_unknown === isUnknown).map((a) => a.id))].sort(
				(a, b) => a - b
			);
		return {
			valued_total: printDecimal(all.reduce((sum, h) => sum + (h.value ?? 0n), 0n)),
			is_valuation_complete: left.length === 0,
			missing_rate_asset_ids: ids(false),
			unknown_asset_ids: ids(true)
		};
	}

	private valuation(query: URLSearchParams) {
		const active = this.accounts.filter((a) => a.status === 'active');
		const banks = [...new Set(active.map((a) => a.institution_name))].sort((a, b) =>
			a === null ? 1 : b === null ? -1 : byText(a.toLowerCase(), b.toLowerCase())
		);
		return {
			quote_asset_id: this.main(),
			...this.summary(active),
			institutions: banks.map((bank) => ({
				institution_name: bank,
				...this.summary(active.filter((a) => a.institution_name === bank))
			})),
			accounts: this.listed(query).map((account) => {
				const holdings = this.valued(account);
				const dates = holdings.flatMap((h) => [h.as_of, h.rate_as_of]).filter((d) => d !== null);
				return {
					account_id: account.id,
					as_of: dates.sort().at(-1) ?? null,
					...this.summary([account]),
					holdings: holdings.map((h) => ({
						holding_id: h.holding.id,
						asset_id: h.holding.asset.id,
						rate: h.rate,
						rate_as_of: h.rate_as_of,
						value: h.value === null ? null : printDecimal(h.value)
					}))
				};
			})
		};
	}
}
