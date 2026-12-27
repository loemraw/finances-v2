/**
 * Bank sync of the fake backend, with SimpleFIN and Plaid behind it. A test says which banks there are and
 * what the next sync finds, and this answers as the spec promises.
 */

import {
	day,
	only,
	parseDecimal,
	printDecimal,
	Refusal,
	required,
	storable,
	StoredAccount,
	text,
	today,
	utc,
	type Answer,
	type BankSays,
	type Body,
	type FakeBackend,
	type Kind
} from '../../accounts/testing/fake-backend';

export interface Problem {
	message: string;
	url: string | null;
	/** Whether logging in again helps, which only Plaid says. */
	needs_login?: boolean;
	/** Whether only another token helps, which only SimpleFIN says. */
	needs_token?: boolean;
}

export interface BankAccount {
	id: string;
	name: string;
	bank: string;
	/** As in the books, so what is owed is negative. */
	balance: { asset: string; quantity: string } | null;
	balance_date: string | null;
	holdings: number;
	account: string | null;
	problem: Problem | null;
	owed: boolean | null;
	asks_owed: boolean;
	/** What the bank says it is, and its last digits. SimpleFIN says neither. */
	kind: Kind | null;
	last4: string | null;
	/** Whether the bank still has it. */
	listed: boolean;
}

export type Provider = 'simplefin' | 'plaid';

export interface Connection {
	id: string;
	provider: Provider;
	name: string;
	synced: string | null;
	next_sync: string | null;
	syncing: boolean;
	waiting_for_history: boolean;
	last_sync: LastSync | null;
	problem: Problem | null;
	accounts: BankAccount[];
}

export interface LastSync {
	at: string;
	added: number;
	moves: number;
	balances: number;
	left_out: number;
}

export interface Alert {
	kind: 'login' | 'stale';
	text: string;
	connection: string;
}

/** An account at a bank, and the one it is in the books. */
export interface StoredBankAccount {
	id: string;
	name: string;
	bank: string;
	/** As the bank says it, so what is owed may be positive. */
	balance: string;
	asset: string;
	date: string;
	holdings: number;
	account: StoredAccount | null;
	problem: Problem | null;
	/** Whether a positive balance is owed, once someone has said so. */
	owed: boolean | null;
	/** The bank never gave a balance that can be read. */
	isUnreadable?: boolean;
	/** Whether the books disagree, for a test that needs the server to say something else. */
	differs?: boolean;
	kind?: Kind | null;
	last4?: string | null;
	/** The bank has it no more, or under another id. */
	isGone?: boolean;
}

export interface StoredConnection {
	id: string;
	provider: Provider;
	synced: string | null;
	problem: Problem | null;
	accounts: StoredBankAccount[];
	/** A sync is running that nobody started on the page. */
	isSyncing?: boolean;
	/** It waits until the bank has sent its history. */
	isWaiting?: boolean;
	lastSync?: LastSync;
	/** What its next sync finds, if that's something else than in `FakeBanks`. */
	next?: Found | undefined;
}

/** A page at Plaid that someone was sent to. */
interface PlaidLink {
	url: string;
	/** The connection it repairs, or null for a new bank. */
	repairs: StoredConnection | null;
	/** What came of it, if anything. */
	outcome: 'done' | 'given up' | null;
	accounts: StoredBankAccount[];
	/** The app has been told that they gave up. */
	isTold: boolean;
}

export interface Found {
	added: number;
	moves: number;
	balances: number;
	/** The access is over, so the sync doesn't work, which is no failed request. */
	ended?: Problem;
	/** What else the sync changes. */
	change?: (connection: StoredConnection) => void;
}

/** Why SimpleFIN can't be asked just now. */
const REFUSALS = {
	'another sync is running': [409, 'A sync is running already.'],
	'there were too many': [429, 'That was too often for today.'],
	'SimpleFIN is silent': [502, "SimpleFIN didn't answer. Nothing was changed."]
} as const;
export type Obstacle = keyof typeof REFUSALS;
/** When SimpleFIN answers again after too many requests: 5:12 PM on the next day in New York. */
export const AGAIN = '2026-12-25T22:11:20Z';
export const reasonOf = (obstacle: Obstacle): string => REFUSALS[obstacle][1];

export const NOT_A_TOKEN = "That isn't a setup token from SimpleFIN.";
export const USED =
	"This token was used already or is wrong. If you didn't use it, disable it at SimpleFIN.";
export const ASKS_OWED: Problem = {
	message: "This waits until you say whether that's what you owe.",
	url: null
};
export const NO_HISTORY: Problem = {
	message: 'Your bank is still sending its history. Try again in a few minutes.',
	url: null
};
export const NOT_LISTED: Problem = {
	message: "Chase doesn't list this account any more.",
	url: null
};
export const NO_KEYS = 'This app has no keys for Plaid.';
export const TOO_LONG_AGO = 'Plaid has at most 730 days of history.';
export const TAKEN = 'That account is brought in already.';

/** A setup token, which is a web address in base64. */
export const tokenFor = (address: string): string => btoa(address);

const isWebAddress = (asset: string) => /^https?:/.test(asset);
const isDebt = (kind: Kind) => kind === 'credit_card' || kind === 'loan';

export class FakeBanks {
	connections: StoredConnection[] = [];
	/** The accounts SimpleFIN lists to whoever connects next. */
	listed: StoredBankAccount[] = [];
	/** The tokens SimpleFIN still exchanges. */
	tokens = new Set<string>();
	/** What the next sync finds. After it, there is nothing new. */
	next: Found = { added: 0, moves: 0, balances: 0 };
	/** Why every request to SimpleFIN is refused, if it is. */
	obstacle: Obstacle | null = null;
	/** Whether the app has keys for Plaid, and whether they are those of the sandbox. */
	plaid = { ready: true, sandbox: false };
	/** Every page at Plaid that was asked for and led to nothing yet. */
	links: PlaidLink[] = [];
	/** When every connection syncs by itself, if it does. */
	nextSync: string | null = null;
	/** What every page says about the banks. */
	alerts: Alert[] = [];
	/** What there is to say after disconnecting a bank at Plaid. */
	note: string | null = null;

	private lastId = 0;
	/** The accounts that are in their first sync. */
	private starting: { listed: StoredBankAccount; account: StoredAccount }[] = [];

	constructor(private readonly backend: FakeBackend) {
		backend.bankSays = (account) => this.says(account);
		backend.bankProblem = (account) => this.problemOf(account);
		backend.serve([
			[
				'GET',
				/^\/api\/connections$/,
				() => ({
					status: 200,
					body: {
						connections: this.connections.map((c) => this.out(c)),
						plaid: { ...this.plaid, waiting: this.isWaiting }
					}
				})
			],
			['GET', /^\/api\/alerts$/, () => ({ status: 200, body: { alerts: this.alerts } })],
			['POST', /^\/api\/connections\/plaid\/links$/, (_, body) => this.openLink(body)],
			['POST', /^\/api\/connections\/plaid\/links\/finish$/, () => this.finishLinks()],
			['POST', /^\/api\/connections\/simplefin$/, (_, body) => this.connect(body)],
			['POST', /^\/api\/connections\/([^/]+)\/accounts$/, (_, body, id) => this.bringIn(id, body)],
			[
				'PUT',
				/^\/api\/connections\/([^/]+\/accounts\/[^/]+)$/,
				(_, body, ids) => this.sayOwed(ids, body)
			],
			['POST', /^\/api\/connections\/([^/]+)\/sync$/, (_, body, id) => this.sync(id, body)],
			['PUT', /^\/api\/connections\/([^/]+)\/token$/, (_, body, id) => this.repair(id, body)],
			['DELETE', /^\/api\/connections\/([^/]+)$/, (_, __, id) => this.disconnect(id)]
		]);
	}

	// Setting up a scenario

	/** An account at a bank, which is left out unless it says which one it is in the books. */
	accountAt(
		bank: string,
		name: string,
		balance: string,
		more: Partial<StoredBankAccount> = {}
	): StoredBankAccount {
		// SimpleFIN's own ids can hold any character, which is why they come encoded.
		const id = [`CON ${bank}`, `ACT;${++this.lastId}|${name}`].map(encodeURIComponent).join(':');
		const usual = { asset: 'USD', date: today(), holdings: 0, account: null, problem: null };
		return { id, bank, name, balance, owed: null, ...usual, ...more };
	}

	/** Adds a connection that someone made before. */
	addConnection(
		accounts: StoredBankAccount[],
		more: Partial<StoredConnection> = {}
	): StoredConnection {
		const provider = more.provider ?? 'simplefin';
		const id = `${provider}-${++this.lastId}`;
		const connection = { id, provider, synced: null, problem: null, accounts, ...more };
		this.connections.push(connection);
		return connection;
	}

	/** What a connection is called: the names of its banks. */
	nameOf({ accounts }: StoredConnection): string {
		return [...new Set(accounts.map(({ bank }) => bank))].join(', ');
	}

	/** Finishes at the page of Plaid that was asked for last, with the accounts they share. */
	finishAtPlaid(accounts: StoredBankAccount[], link = this.links.at(-1)!): void {
		Object.assign(link, { outcome: 'done', accounts });
	}

	/** Closes that page without finishing. */
	giveUpAtPlaid(link = this.links.at(-1)!): void {
		link.outcome = 'given up';
	}

	// Answering

	private get isWaiting(): boolean {
		return this.links.some(({ isTold }) => !isTold);
	}

	private openLink(body: Body): Answer {
		only(body, ['connection']);
		if (!this.plaid.ready) throw new Refusal(503, NO_KEYS);
		const id = text(body, 'connection');
		const repairs = id === null ? null : this.connection(id);
		if (repairs?.provider === 'simplefin') throw new Refusal(409, "That one isn't at Plaid");
		const url = `https://secure.plaid.example/hl/made-up-${++this.lastId}`;
		this.links.push({ url, repairs, outcome: null, accounts: [], isTold: false });
		return { status: 201, body: { url, expires: utc(Date.now() + 30 * 60_000) } };
	}

	/** Connects what someone finished at Plaid. Tells each of them, and each who gave up, once. */
	private finishLinks(): Answer {
		const done = this.links.filter(({ outcome }) => outcome === 'done');
		this.links = this.links.filter((link) => !done.includes(link));
		const connections = done.map(({ repairs, accounts }) => {
			if (!repairs) return this.addConnection(accounts, { provider: 'plaid' });
			return Object.assign(repairs, { problem: null, accounts });
		});
		const left = this.links.filter((link) => link.outcome === 'given up' && !link.isTold);
		for (const link of left) link.isTold = true;
		return {
			status: 200,
			body: {
				connections: connections.map((connection) => this.out(connection)),
				gave_up: left.length > 0,
				waiting: this.isWaiting
			}
		};
	}

	private connection(id: string): StoredConnection {
		const connection = this.connections.find((one) => one.id === id);
		if (!connection) throw new Refusal(404, 'There is no such connection');
		return connection;
	}

	/** Exchanges a token, which works once. */
	private exchange(body: Body): void {
		only(body, ['token']);
		const token = required(body, 'token').replace(/\s+/g, '');
		let address = '';
		try {
			address = atob(token);
		} catch {
			// which leaves it without an address
		}
		if (!address.startsWith('https://')) throw new Refusal(422, NOT_A_TOKEN);
		if (this.obstacle === 'SimpleFIN is silent') this.expectNoObstacle();
		if (!this.tokens.delete(token)) throw new Refusal(409, USED);
	}

	private connect(body: Body): Answer {
		this.exchange(body);
		return { status: 201, body: this.out(this.addConnection(this.listed)) };
	}

	private repair(id: string, body: Body): Answer {
		const connection = this.connection(id);
		if (connection.provider === 'plaid') throw new Refusal(409, 'That is for SimpleFIN');
		this.exchange(body);
		connection.problem = null;
		return { status: 200, body: this.out(connection) };
	}

	private disconnect(id: string): Answer {
		const connection = this.connection(id);
		this.connections = this.connections.filter((one) => one !== connection);
		if (connection.provider === 'plaid' && this.note) {
			return { status: 200, body: { note: this.note } };
		}
		return { status: 204 };
	}

	private expectNoObstacle(): void {
		if (this.obstacle === null) return;
		const [status, detail] = REFUSALS[this.obstacle];
		throw new Refusal(status, detail, status === 429 ? { again: AGAIN } : {});
	}

	/** What the app keeps about a sync, whoever or whatever started it. */
	private remember(
		connection: StoredConnection,
		counts: Omit<LastSync, 'at' | 'left_out'>,
		works: boolean
	): void {
		const isBehind = (one: StoredBankAccount) => !works || one.problem || one.isUnreadable;
		const left_out = connection.accounts.filter((one) => one.account && isBehind(one)).length;
		connection.lastSync = { at: utc(Date.now()), ...counts, left_out };
	}

	/** Does what a sync does that comes by itself. The page isn't told. */
	syncByItself(connection: StoredConnection): void {
		this.found(connection);
	}

	private sync(id: string, body: Body): Answer {
		only(body, []);
		const connection = this.connection(id);
		if (this.obstacle === 'SimpleFIN is silent') {
			connection.problem ??= { message: reasonOf(this.obstacle), url: null };
			this.remember(connection, { added: 0, moves: 0, balances: 0 }, false);
		}
		this.expectNoObstacle();
		const { added, moves, balances } = connection.next ?? this.next;
		if (added + moves + balances === 0) return this.found(connection);
		return this.backend.write(`Sync ${this.serviceOf(connection)}`, () => this.found(connection));
	}

	/** Does what the next sync finds, and answers with it. */
	private found(connection: StoredConnection, isFirst = false): Answer {
		const { change, ended, ...counts } = connection.next ?? this.next;
		Object.assign(connection, { isSyncing: false, isWaiting: false });
		if (connection.next) connection.next = undefined;
		else this.next = { added: 0, moves: 0, balances: 0 };
		if (ended) connection.problem = ended;
		else Object.assign(connection, { synced: utc(Date.now()), problem: null });
		change?.(connection);
		this.leaveOutFailed(connection);
		this.remember(connection, counts, !ended);
		if (!ended && (isFirst || counts.added + counts.moves + counts.balances > 0)) {
			for (const listed of connection.accounts) {
				const { account, asset, problem, isUnreadable } = listed;
				const isWhole = !problem && !isUnreadable && !this.asksOwed(listed);
				if (account?.everyday && isWhole && listed.differs === undefined) {
					this.backend.settle(account, asset, this.balanceOf(listed));
				}
			}
		}
		return { status: 200, body: { ...counts, connection: this.out(connection) } };
	}

	/** An account whose first sync has a problem isn't brought in, and says why. */
	private leaveOutFailed({ accounts }: StoredConnection): void {
		for (const { listed, account } of this.starting.splice(0)) {
			if (!listed.problem) {
				if (!this.backend.accounts.includes(account)) this.backend.accounts.push(account);
				for (const old of accounts.filter((one) => one !== listed && one.account === account)) {
					accounts.splice(accounts.indexOf(old), 1);
				}
			} else Object.assign(listed, { account: null, owed: null });
		}
	}

	private serviceOf(connection: StoredConnection): string {
		return connection.provider === 'plaid' ? this.nameOf(connection) : 'SimpleFIN';
	}

	private bringIn(id: string, body: Body): Answer {
		const connection = this.connection(id);
		only(body, ['since', 'accounts']);
		const isPlaid = connection.provider === 'plaid';
		const since = day(body, 'since');
		if (since > today()) throw new Refusal(422, "since can't be in the future");
		if (isPlaid && Date.parse(today()) - Date.parse(since) > 730 * 86_400_000) {
			throw new Refusal(422, TOO_LONG_AGO);
		}
		if (!Array.isArray(body.accounts) || body.accounts.length === 0) {
			throw new Refusal(422, 'accounts must say what to bring in');
		}
		const taken = new Set(
			this.connections.flatMap((c) => c.accounts.map((a) => (a.isGone ? null : a.account)))
		);
		const chosen = (body.accounts as Body[]).map((one) => {
			only(one, ['id', 'owed', 'new', 'account']);
			const listed = connection.accounts.find((account) => account.id === one.id);
			if (!listed) throw new Refusal(422, 'The bank has no such account');
			if (listed.account !== null) throw new Refusal(409, TAKEN);
			if (isWebAddress(listed.asset) || listed.isUnreadable)
				throw new Refusal(422, `${listed.name} can't be brought in`);
			if (Boolean(one.new) === Boolean(one.account)) {
				throw new Refusal(422, 'An account is either new or here already');
			}
			const account = one.new ? this.created(one.new as Body) : this.existing(one.account);
			if (taken.has(account)) throw new Refusal(409, TAKEN);
			taken.add(account);
			const isAsked = !isPlaid && isDebt(account.kind) && parseDecimal(listed.balance) > 0n;
			if (isAsked && typeof one.owed !== 'boolean') {
				throw new Refusal(422, `Say whether you owe what ${listed.name} has`);
			}
			return { listed, account, owed: isAsked ? one.owed === true : null };
		});
		this.expectNoObstacle();
		return this.backend.write(`Add accounts from ${this.serviceOf(connection)}`, () => {
			for (const { listed, account, owed } of chosen) {
				Object.assign(listed, { account, owed, problem: null });
				this.starting.push({ listed, account });
			}
			return this.found(connection, true);
		});
	}

	private sayOwed(ids: string, body: Body): Answer {
		const [id = '', account = ''] = ids.split('/accounts/');
		const connection = this.connection(id);
		only(body, ['owed']);
		if (typeof body.owed !== 'boolean') throw new Refusal(422, 'owed must be given');
		const { owed } = body;
		const listed = connection.accounts.find((one) => one.id === account);
		if (!listed?.account) throw new Refusal(404, 'There is no such account');
		if (!isDebt(listed.account.kind)) throw new Refusal(422, "That's no card or loan");
		return this.backend.write(`Say what ${listed.account.name} owes`, () => {
			listed.owed = owed;
			return { status: 200, body: this.out(connection) };
		});
	}

	/** Whether a positive balance waits for someone to say if it's owed. */
	private asksOwed(listed: StoredBankAccount): boolean {
		const { account, owed, balance, isUnreadable } = listed;
		const at = this.connections.find(({ accounts }) => accounts.includes(listed));
		if (at?.provider === 'plaid') return false;
		const isOpen = account !== null && isDebt(account.kind) && owed === null;
		return isOpen && !isUnreadable && parseDecimal(balance) > 0n;
	}

	private balanceOf({ balance, owed }: StoredBankAccount): string {
		return owed ? printDecimal(-parseDecimal(balance)) : balance;
	}

	private created(fields: Body): StoredAccount {
		only(fields, ['name', 'bank', 'last4', 'kind']);
		const kinds: unknown[] = ['checking', 'savings', 'credit_card', 'loan', 'investments', 'other'];
		if (!kinds.includes(fields.kind)) throw new Refusal(422, 'kind is not known');
		const account = new StoredAccount({
			name: storable(required(fields, 'name'), 'name')!,
			bank: storable(text(fields, 'bank'), 'bank'),
			last4: storable(text(fields, 'last4'), 'last4'),
			kind: fields.kind as Kind
		});
		if (this.backend.accounts.some(({ id }) => id.toLowerCase() === account.id.toLowerCase())) {
			throw new Refusal(409, `There is already an account called ${account.name}`);
		}
		return account;
	}

	private existing(id: unknown): StoredAccount {
		const account = this.backend.accounts.find((one) => one.id === id);
		if (!account || account.closed !== null) throw new Refusal(422, 'There is no such account');
		return account;
	}

	private out(connection: StoredConnection): Connection {
		const { id, provider, synced, problem, accounts } = connection;
		const full = (one: Problem | null) => one && { needs_login: false, needs_token: false, ...one };
		return {
			...{ id, provider, name: this.nameOf(connection), synced, problem: full(problem) },
			...{ next_sync: this.nextSync, syncing: connection.isSyncing ?? false },
			waiting_for_history: connection.isWaiting ?? false,
			last_sync: connection.lastSync ?? null,
			accounts: accounts.map((account) => ({
				...{ id: account.id, name: account.name, bank: account.bank },
				balance: account.isUnreadable
					? null
					: { asset: account.asset, quantity: this.balanceOf(account) },
				balance_date: account.isUnreadable ? null : account.date,
				...{ holdings: account.holdings, account: account.account?.id ?? null },
				problem: full(account.problem ?? (this.asksOwed(account) ? ASKS_OWED : null)),
				...{ owed: account.owed, asks_owed: this.asksOwed(account) },
				...{ kind: account.kind ?? null, last4: account.last4 ?? null },
				listed: !account.isGone
			}))
		};
	}

	private problemOf(account: StoredAccount): Problem | null {
		const listed = this.connections
			.flatMap(({ accounts }) => accounts)
			.find((one) => one.account === account);
		return (listed && (listed.problem ?? (this.asksOwed(listed) ? ASKS_OWED : null))) ?? null;
	}

	/** With the sign the books use, so what is owed is negative. */
	private says(account: StoredAccount): BankSays | null {
		const listed = this.connections
			.flatMap(({ accounts }) => accounts)
			.find((one) => one.account === account);
		if (!listed || listed.isUnreadable || this.asksOwed(listed)) return null;
		const { asset, date } = listed;
		const quantity = this.balanceOf(listed);
		const held = this.backend.assets.find(({ symbol }) => symbol === asset);
		const inBooks = (held && this.backend.quantityOf(account, held)) ?? '0';
		const isOff = account.everyday && parseDecimal(inBooks) !== parseDecimal(quantity);
		return { balance: { asset, quantity }, date, differs: listed.differs ?? isOff };
	}
}
