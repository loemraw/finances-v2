/**
 * Bank sync of the fake backend, with SimpleFIN behind it. A test says which banks there are and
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
}

export interface Connection {
	id: string;
	provider: 'simplefin';
	name: string;
	synced: string | null;
	problem: Problem | null;
	accounts: BankAccount[];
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
}

export interface StoredConnection {
	id: string;
	synced: string | null;
	problem: Problem | null;
	accounts: StoredBankAccount[];
}

interface Found {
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
	'there were too many': [429, 'That was too often for today. Syncing works again at 5:12 PM.'],
	'SimpleFIN is silent': [502, "SimpleFIN didn't answer. Nothing was changed."]
} as const;
export type Obstacle = keyof typeof REFUSALS;
export const reasonOf = (obstacle: Obstacle): string => REFUSALS[obstacle][1];

export const NOT_A_TOKEN = "That isn't a setup token from SimpleFIN.";
export const USED =
	"This token was used already or is wrong. If you didn't use it, disable it at SimpleFIN.";
export const ASKS_OWED: Problem = {
	message: "This waits until you say whether that's what you owe.",
	url: null
};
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

	private lastId = 0;

	constructor(private readonly backend: FakeBackend) {
		backend.bankSays = (account) => this.says(account);
		backend.bankProblem = (account) => this.problemOf(account);
		backend.serve([
			[
				'GET',
				/^\/api\/connections$/,
				() => ({ status: 200, body: { connections: this.connections.map((c) => this.out(c)) } })
			],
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
		const id = `simplefin-${++this.lastId}`;
		const connection = { id, synced: null, problem: null, accounts, ...more };
		this.connections.push(connection);
		return connection;
	}

	/** What a connection is called: the names of its banks. */
	nameOf({ accounts }: StoredConnection): string {
		return [...new Set(accounts.map(({ bank }) => bank))].join(', ');
	}

	// Answering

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
		this.exchange(body);
		connection.problem = null;
		return { status: 200, body: this.out(connection) };
	}

	private disconnect(id: string): Answer {
		const connection = this.connection(id);
		this.connections = this.connections.filter((one) => one !== connection);
		return { status: 204 };
	}

	private expectNoObstacle(): void {
		if (this.obstacle === null) return;
		const [status, detail] = REFUSALS[this.obstacle];
		throw new Refusal(status, detail);
	}

	private sync(id: string, body: Body): Answer {
		only(body, []);
		const connection = this.connection(id);
		this.expectNoObstacle();
		const { added, moves, balances } = this.next;
		if (added + moves + balances === 0) return this.found(connection);
		return this.backend.write('Sync SimpleFIN', () => this.found(connection));
	}

	/** Does what the next sync finds, and answers with it. */
	private found(connection: StoredConnection, isFirst = false): Answer {
		const { change, ended, ...counts } = this.next;
		this.next = { added: 0, moves: 0, balances: 0 };
		if (ended) connection.problem = ended;
		else connection.synced = utc(Date.now());
		change?.(connection);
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

	private bringIn(id: string, body: Body): Answer {
		const connection = this.connection(id);
		only(body, ['since', 'accounts']);
		if (day(body, 'since') > today()) throw new Refusal(422, "since can't be in the future");
		if (!Array.isArray(body.accounts) || body.accounts.length === 0) {
			throw new Refusal(422, 'accounts must say what to bring in');
		}
		const taken = new Set(this.connections.flatMap((c) => c.accounts.map((a) => a.account)));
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
			const isAsked = isDebt(account.kind) && parseDecimal(listed.balance) > 0n;
			if (isAsked && typeof one.owed !== 'boolean') {
				throw new Refusal(422, `Say whether you owe what ${listed.name} has`);
			}
			return { listed, account, owed: isAsked ? one.owed === true : null };
		});
		this.expectNoObstacle();
		return this.backend.write('Add accounts from SimpleFIN', () => {
			for (const { listed, account, owed } of chosen) {
				Object.assign(listed, { account, owed });
				if (!this.backend.accounts.includes(account)) this.backend.accounts.push(account);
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
	private asksOwed({ account, owed, balance, isUnreadable }: StoredBankAccount): boolean {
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
		const { id, synced, problem, accounts } = connection;
		return {
			...{ id, provider: 'simplefin', name: this.nameOf(connection), synced, problem },
			accounts: accounts.map((account) => ({
				...{ id: account.id, name: account.name, bank: account.bank },
				balance: account.isUnreadable
					? null
					: { asset: account.asset, quantity: this.balanceOf(account) },
				balance_date: account.isUnreadable ? null : account.date,
				...{ holdings: account.holdings, account: account.account?.id ?? null },
				problem: account.problem ?? (this.asksOwed(account) ? ASKS_OWED : null),
				...{ owed: account.owed, asks_owed: this.asksOwed(account) }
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
