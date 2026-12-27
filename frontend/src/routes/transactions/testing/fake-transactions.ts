/**
 * The transactions of the fake backend, and the endpoints about them. As in the real books, the
 * hledger text is all that is kept, and everything else is read from it. They don't count in what
 * `FakeBackend` says an account holds.
 */

import {
	compare,
	day,
	decimal,
	only,
	parseDecimal,
	printDecimal,
	Refusal,
	required,
	STALE,
	text,
	today,
	type Answer,
	type Body,
	type FakeBackend
} from '../../accounts/testing/fake-backend';

export interface Amount {
	asset: string;
	quantity: string;
}

export interface Posting {
	account: string;
	amount: Amount;
	cost: Amount | null;
	note: string | null;
}

export interface Transaction {
	id: string;
	date: string;
	payee: string;
	note: string | null;
	/** As it is in the books. */
	text: string;
	review: 'to_review' | 'reviewed' | null;
	upcoming: boolean;
	kind: 'spending' | 'income' | 'move' | 'trade' | 'other';
	change: Amount[];
	accounts: string[];
	categories: string[];
	postings: Posting[];
}

/** What a figure on another page is made of: how much of each transaction counts, by its id. */
export interface Figure {
	parts: Record<string, string>;
	total: string;
}

interface Stored {
	id: string;
	text: string;
}

/** What hledger 2 says about the search `date:nonsense`. */
export const BAD_DATE = 'hledger: Error: "date:nonsense" gave a date parse error ()';
/** And about `expr:(a`, pointing at a place in it. */
export const BAD_EXPRESSION = [
	'hledger: Error: failed to parse query:1:3:',
	'  |',
	'1 | (a',
	'  |   ^',
	'unexpected end of input',
	`expecting "and", "or", or ')'`
].join('\n');
/** What hledger says about a month that there isn't. */
export const NO_DATE = 'This is not a valid date, please fix it.';
/** What hledger says about a text that doesn't add up. */
export const NO_MOVE = "This isn't a move that a sync made out of two transactions.";
export const UNBALANCED = 'This transaction is unbalanced.';
/** What is said about an account that doesn't count, because its line became part of the first one. */
export const swallowed = (account: string, by: 'the payee' | 'a comment') =>
	`${account} is part of ${by} now, so its amount doesn't count. Put it on a line of its own.`;
/** What is said about an empty line, which ends a transaction. */
export const EMPTY_LINE = "There's an empty line in between, and a transaction ends there.";
/** And about a number that could be anything. */
export const amountOfWhat = (quantity: string) =>
	`What is ${quantity} an amount of? Write it after the number, such as ${quantity} USD.`;
/** What the app says when one of two halves isn't as it was any more, before it joins them. */
export const NOT_JOINED = {
	changed: 'This changed since you opened it. Look at it again first.',
	otherChanged: 'The other half changed since you opened it. Look at it again first.',
	otherGone: "The other half isn't in your books any more."
};
/** What is said when something else needs a look than what the list showed. */
export const LIST_CHANGED = 'What there is to review changed since you opened it.';

const isOwn = (account: string) => /^(Assets|Liabilities):/.test(account);
const isCategory = (account: string) => /^(Income|Expenses):/.test(account);
const isPosting = (line: string) => /^\s+[^\s;]/.test(line);
const unique = (names: string[]) => [...new Set(names)];

/** Why hledger can't read a text, in a sentence, and the line it is about if it is a single one. */
class Unreadable extends Refusal {
	constructor(
		why: string,
		readonly line: number | null
	) {
		super(422, why);
	}
}

function refuse(why: string, line: number | null = null): never {
	throw new Unreadable(why, line);
}

const isNumber = (typed: string) => /^-?\d+(\.\d+)?$/.test(typed);
const misread = (typed: string) => `There's something here that can't be read: ${typed}`;

function readAmount(typed: string, line: number): { amount: Amount; cost: Amount | null } {
	const [quantity = '', asset = '', ...rest] = typed.replaceAll(',', '').split(' ');
	if (!isNumber(quantity)) refuse(misread(typed), line);
	if (!asset) refuse(amountOfWhat(quantity), line);
	const amount = { asset, quantity: printDecimal(parseDecimal(quantity)) };
	if (rest.length === 0) return { amount, cost: null };
	if (rest[0] !== '@@') refuse(misread(rest[0]!), line); // `@` is nothing the tests need
	return { amount, cost: readAmount(rest.slice(1).join(' '), line).amount };
}

/** What amounts add up to in each asset, without those that add up to nothing. */
function sum(amounts: Amount[]): Amount[] {
	const totals = new Map<string, bigint>();
	for (const { asset, quantity } of amounts) {
		totals.set(asset, (totals.get(asset) ?? 0n) + parseDecimal(quantity));
	}
	return [...totals]
		.filter(([, total]) => total !== 0n)
		.map(([asset, total]) => ({ asset, quantity: printDecimal(total) }));
}

/** What a posting counts as when the whole must add up to nothing. */
function weight({ amount, cost }: Pick<Posting, 'amount' | 'cost'>): Amount {
	if (cost === null || !amount.quantity.startsWith('-')) return cost ?? amount;
	return { asset: cost.asset, quantity: `-${cost.quantity}` };
}

function readPostings(lines: { line: number; text: string }[]): Posting[] {
	const parts = lines.map(({ line, text }) => {
		const [said = '', ...comment] = text.split(';');
		const [account = '', ...typed] = said.trim().split(/ {2,}/);
		const note = comment.join(';').trim() || null;
		return { line, account, typed: typed.join(' '), note };
	});
	const known = parts.flatMap(({ typed, line }) => (typed ? [readAmount(typed, line)] : []));
	const rest = sum(known.map(weight));
	const blanks = parts.length - known.length;
	if (parts.length < 2 || blanks > 1 || rest.length > blanks) refuse(UNBALANCED);
	return parts.map(({ line, account, typed, note }) => {
		if (typed) return { account, ...readAmount(typed, line), note };
		const { asset, quantity } = rest[0] ?? { asset: 'USD', quantity: '0' };
		const amount = { asset, quantity: printDecimal(-parseDecimal(quantity)) };
		return { account, amount, cost: null, note };
	});
}

function kindOf(postings: Posting[], change: Amount[]): Transaction['kind'] {
	const others = postings.map(({ account }) => account).filter((account) => !isOwn(account));
	if (others.length === 0) return change.length === 0 ? 'move' : 'trade';
	if (change.length !== 1 || !others.some(isCategory)) return 'other';
	return change[0]!.quantity.startsWith('-') ? 'spending' : 'income';
}

function read({ id, text: whole }: Stored): Transaction {
	const lines = whole.split('\n').map((text, index) => ({ line: index + 1, text }));
	const first = lines.shift()!.text;
	const last = lines.findLastIndex(({ text }) => text.trim() !== '');
	const empty = lines.slice(0, last).find(({ text }) => text.trim() === '');
	const header = /^(\d{4}-\d\d-\d\d) (?:([!*]) )?([^;]*)/.exec(first);
	if (!header) refuse(misread(first), 1);
	if (Number(header[1]!.slice(5, 7)) > 12) refuse(NO_DATE, 1);
	const [, date = '', mark, description = ''] = header;
	const ACCOUNT = /(?:Assets|Liabilities|Income|Expenses):(?:[^\s;]| (?! ))+/;
	const [inPayee] = ACCOUNT.exec(description) ?? [];
	if (inPayee) refuse(swallowed(inPayee.trim(), 'the payee'), 1);
	const comment = first.slice(header[0].length);
	const [inComment] = new RegExp(`${ACCOUNT.source}(?= {2,}-?\\d)`).exec(comment) ?? [];
	if (inComment) refuse(swallowed(inComment, 'a comment'), 1);
	const [payee = '', ...note] = description.split('|').map((part) => part.trim());
	if (empty) refuse(EMPTY_LINE, empty.line);
	const postings = readPostings(lines.filter(({ text }) => isPosting(text)));
	const own = postings.filter(({ account }) => isOwn(account));
	const change = sum(own.map(({ amount }) => amount));
	const names = unique(postings.map(({ account }) => account));
	return {
		...{ id, date, payee, text: whole, change, postings },
		note: note.join('|') || null,
		review: mark === '!' ? 'to_review' : mark === '*' ? 'reviewed' : null,
		upcoming: date > today(),
		kind: kindOf(postings, change),
		accounts: names.filter(isOwn),
		categories: names.filter((name) => !isOwn(name))
	};
}

/** A transaction that isn't in the books, such as one that was deleted. */
export function outsideBooks(entry: string): Transaction {
	return read({ id: 'gone', text: entry });
}

/** What hledger makes of a text, as the spec has it. */
export interface Reading {
	review: Transaction['review'];
	parts: {
		/** In the text, from 1. */
		line: number;
		account: string;
		amounts: Amount[];
		is_rest: boolean;
		is_new: boolean;
	}[];
	problem: { message: string; line: number | null } | null;
}

export class FakeTransactions {
	/** Every text that hledger was asked about without saving it. */
	readonly asked: string[] = [];
	/** Which transactions those texts would replace. */
	readonly askedFor: unknown[] = [];
	/** In the order of the books. */
	private stored: Stored[] = [];
	/** Every category in `accounts.journal`. */
	private declared = new Set<string>();
	/** Everything there was to review in some list. Its version is its place here. */
	private versions: string[] = [];
	/** The two transactions behind each move that a sync recognized. */
	private halves = new Map<string, [string, string]>();
	/** Those that figures on other pages lead to, by the search that finds them. */
	private figures = new Map<string, Figure>();
	private lastId = 0;

	constructor(private readonly backend: FakeBackend) {
		backend.serve([
			['GET', /^\/api\/transactions$/, (query) => this.list(query)],
			['GET', /^\/api\/categories$/, () => ({ status: 200, body: this.categories() })],
			['POST', /^\/api\/transactions$/, (_, body) => this.create(body)],
			['GET', /^\/api\/payees$/, () => ({ status: 200, body: this.payees() })],
			['GET', /^\/api\/transactions\/([^/]+)\/halves$/, (_, __, id) => this.sayHalves(id)],
			['POST', /^\/api\/transactions\/([^/]+)\/join$/, (_, body, id) => this.join(id, body)],
			['POST', /^\/api\/transactions\/review$/, (_, body) => this.markAll(body)],
			['POST', /^\/api\/transactions\/([^/]+)\/apart$/, (_, body, id) => this.takeApart(id, body)],
			['PATCH', /^\/api\/transactions\/([^/]+)$/, (_, body, id) => this.change(id, body)],
			['POST', /^\/api\/entries\/read$/, (_, body) => this.readUnsaved(body)],
			['GET', /^\/api\/entries\/([^/]+)$/, (_, __, id) => this.entry(id)],
			['PUT', /^\/api\/entries\/([^/]+)$/, (_, body, id) => this.replace(id, body)],
			['DELETE', /^\/api\/entries\/([^/]+)$/, (_, body, id) => this.remove(id, body)]
		]);
	}

	// Setting up a scenario, and looking at the books

	/** Adds a transaction at the end of the books, and returns its id. */
	add(entry: string): string {
		const id = `t${++this.lastId}`;
		this.stored.push({ id, text: '' });
		this.edit(id, entry);
		return id;
	}

	/** Adds a move that a sync made out of two transactions. */
	addRecognized(move: string, halves: [string, string]): string {
		const id = this.add(move);
		this.halves.set(id, halves);
		return id;
	}

	/**
	 * Has a figure on another page lead to these transactions, by its search. The total is said
	 * apart from its parts, so that a test can tell which one a page shows.
	 */
	behind(q: string, parts: Record<string, string>, total: string): void {
		this.figures.set(q, { parts, total });
	}

	/** Changes a transaction as someone else would, who keeps its id. */
	edit(id: string, entry: string): void {
		const text = entry.includes(`id:${id}`) ? entry : entry.replace(/$/m, `  ; id:${id}`);
		const { categories } = read({ id, text });
		this.find(id).text = text;
		for (const name of categories.filter(isCategory)) this.declared.add(name);
	}

	/** Takes a transaction out, as someone else would: by deleting it, or undoing that it was added. */
	drop(id: string): void {
		this.stored.splice(this.stored.indexOf(this.find(id)), 1);
	}

	/** Adds categories that no transaction uses. */
	declare(...categories: string[]): void {
		for (const category of categories) this.declared.add(category);
	}

	textOf(id: string): string {
		return this.find(id).text;
	}

	get(id: string): Transaction {
		return read(this.find(id));
	}

	/** Every transaction, in the order of the books. */
	get all(): Transaction[] {
		return this.stored.map(read);
	}

	// Answering

	private find(id: string): Stored {
		const found = this.stored.find((stored) => stored.id === id);
		if (!found) throw new Refusal(404, "There's no such transaction.");
		return found;
	}

	private has(id: string): boolean {
		return this.stored.some((stored) => stored.id === id);
	}

	/** The transaction someone wants to change, if it is still as they saw it. */
	private expected(id: string, body: Body): Stored {
		const stored = this.find(id);
		if (typeof body.expected !== 'string') throw new Refusal(422, 'expected must be given');
		if (body.expected !== stored.text) throw new Refusal(409, STALE);
		return stored;
	}

	/** What a search finds, newest first, and on one day the last one in the books first. */
	private search(q: string): Transaction[] {
		const figure = this.figures.get(q);
		const terms = q.match(/(?:[^\s"]|"[^"]*")+/g) ?? [];
		const isFound = (transaction: Transaction) =>
			figure ? transaction.id in figure.parts : terms.every((term) => this.fits(transaction, term));
		return this.all
			.map((transaction, order) => ({ transaction, order }))
			.filter(({ transaction }) => isFound(transaction))
			.sort((a, b) => compare(b.transaction.date, a.transaction.date) || b.order - a.order)
			.map(({ transaction }) => transaction);
	}

	private fits(transaction: Transaction, term: string): boolean {
		if (term.startsWith('not:')) return !this.fits(transaction, term.slice(4));
		const { payee, note, review, postings } = transaction;
		const [, prefix, words = ''] = /^(?:(\w+):)?(.*)$/.exec(term.replaceAll('"', '')) ?? [];
		const description = note === null ? payee : `${payee} | ${note}`;
		const accounts = postings.map(({ account }) => account);
		const has = (texts: string[]) =>
			texts.some((said) => said.toLowerCase().includes(words.toLowerCase()));
		if (prefix === undefined) return has([description, ...accounts]);
		const matches = (texts: string[]) => texts.some((said) => new RegExp(words, 'i').test(said));
		if (prefix === 'acct') return matches(accounts);
		if (prefix === 'desc') return matches([description]);
		if (prefix === 'payee') return matches([payee]);
		if (prefix === 'tag' && words.startsWith('id=')) {
			return new RegExp(words.slice(3)).test(transaction.id);
		}
		if (prefix === 'date' && /^\d{4}-\d\d-\d\d$/.test(words)) return transaction.date === words;
		const [, sign, size] = /^(<=|>=|[<>=]?)(\d+(?:\.\d+)?)$/.exec(words) ?? [];
		if (prefix === 'amt' && size !== undefined) {
			return postings.some(({ amount }) => {
				const difference = parseDecimal(amount.quantity.replace('-', '')) - parseDecimal(size);
				if (difference === 0n) return sign !== '<' && sign !== '>';
				return Boolean(sign?.startsWith(difference > 0n ? '>' : '<'));
			});
		}
		if (prefix === 'status' && words === '!') return review === 'to_review';
		if (term === 'date:nonsense') throw new Refusal(422, BAD_DATE);
		if (term === 'expr:(a') throw new Refusal(422, BAD_EXPRESSION);
		this.backend.mistakes.push(`the fake backend doesn't know the search "${term}"`);
		return false;
	}

	private list(query: URLSearchParams): Answer {
		only(Object.fromEntries(query), ['q', 'before', 'limit', 'counted']);
		if (Number(query.get('limit') ?? 1) > 1000) throw new Refusal(422, 'limit is too high');
		const found = this.search(query.get('q') ?? '');
		const figure = this.countedIn(query);
		const { page, next } = this.backend.page(found, query, 100);
		const count = (some: Transaction[]) => some.filter((t) => t.review === 'to_review').length;
		const counts = { to_review: count(this.all), to_review_found: count(found) };
		const version = this.versionOf(query.get('q') ?? '');
		return {
			status: 200,
			body: {
				transactions: page.map((one) => ({ ...one, counted: figure?.parts[one.id] ?? null })),
				...{ next, ...counts, to_review_version: version },
				counted_total: figure?.total ?? null,
				counted_count: figure ? found.length : null
			}
		};
	}

	/** What counts of each transaction, for a list that was opened from a figure. */
	private countedIn(query: URLSearchParams): Figure | null {
		const counted = query.get('counted') ?? 'false';
		if (counted !== 'true' && counted !== 'false') throw new Refusal(422, 'counted is not known');
		if (counted === 'false') return null;
		if (this.backend.main === null) throw new Refusal(409, 'Choose your main asset first');
		const figure = this.figures.get(query.get('q') ?? '');
		if (!figure) this.backend.mistakes.push(`no figure leads to the search "${query.get('q')}"`);
		return figure ?? null;
	}

	/** Another one as soon as a search finds others to review, or one of them has another text. */
	versionOf(q: string): string {
		const found = JSON.stringify(this.toReview(q).map(({ id, text }) => [id, text]));
		if (!this.versions.includes(found)) this.versions.push(found);
		return `version-${this.versions.indexOf(found)}`;
	}

	private toReview(q: string): Transaction[] {
		return this.search(q).filter(({ review }) => review === 'to_review');
	}

	private categories() {
		const postings = this.all.flatMap((transaction) => transaction.postings);
		const categories = [...this.declared].sort(compare).map((id) => ({
			id,
			used: postings.filter(({ account }) => account === id).length
		}));
		return { categories };
	}

	private isKnown(name: string): boolean {
		return this.declared.has(name) || this.backend.accounts.some(({ id }) => id === name);
	}

	/** The most used first, and in the order of the alphabet if they are used as much. */
	private payees() {
		const names = this.all.map(({ payee }) => payee);
		const payees = unique(names).map((name) => ({
			name,
			used: names.filter((other) => other === name).length
		}));
		return { payees: payees.sort((a, b) => b.used - a.used || compare(a.name, b.name)) };
	}

	/** Those that could be the other half of a move, the closest first. */
	halvesOf(id: string): Transaction[] {
		const one = this.get(id);
		const isHalf = ({ accounts, categories, change }: Transaction) =>
			accounts.length === 1 && categories.length === 1 && change.length === 1;
		const days = ({ date }: Transaction) =>
			Math.abs(Date.parse(date) - Date.parse(one.date)) / 86_400_000;
		if (!isHalf(one)) return [];
		return this.all
			.filter((other) => isHalf(other) && other.accounts[0] !== one.accounts[0])
			.filter(({ change }) => sum([...change, ...one.change]).length === 0)
			.filter((other) => days(other) <= 10)
			.sort((a, b) => days(a) - days(b))
			.slice(0, 5);
	}

	private sayHalves(id: string): Answer | null {
		if (!this.has(id)) return null;
		return { status: 200, body: { transactions: this.halvesOf(id) } };
	}

	private join(id: string, body: Body): Answer {
		only(body, ['expected', 'other', 'other_expected']);
		const [asked, otherId] = [this.find(id), required(body, 'other')];
		if (required(body, 'expected') !== asked.text) throw new Refusal(409, NOT_JOINED.changed);
		if (!this.has(otherId)) throw new Refusal(404, NOT_JOINED.otherGone);
		const other = this.find(otherId);
		if (required(body, 'other_expected') !== other.text) {
			throw new Refusal(409, NOT_JOINED.otherChanged);
		}
		if (!this.halvesOf(id).some((half) => half.id === other.id)) {
			throw new Refusal(422, "These aren't the two halves of a move");
		}
		// As in a move that a sync recognized, the one where the money left takes in the other.
		const isFirst = this.get(asked.id).change[0]!.quantity.startsWith('-');
		const [stored, second] = isFirst ? [asked, other] : [other, asked];
		const [left, arrived] = [this.get(stored.id), this.get(second.id)];
		const [own] = left.change;
		const [from, to] = [left.accounts[0]!, arrived.accounts[0]!];
		const date = left.date < arrived.date ? left.date : arrived.date;
		const name = [from, to].map((account) => account.split(':').at(-1)).join(' → ');
		const text = [
			`${date} * ${name}`,
			`    ${from}  ${own!.quantity} ${own!.asset}`,
			`    ${to}`
		].join('\n');
		return this.backend.write(`Join ${this.get(stored.id).payee}`, () => {
			this.edit(stored.id, text);
			this.stored.splice(this.stored.indexOf(second), 1);
			return { status: 200, body: this.get(stored.id) };
		});
	}

	private knownCategory(id: string): string {
		if (!this.declared.has(id)) throw new Refusal(422, `There is no category called ${id}`);
		return id;
	}

	private ownAccount(id: string): string {
		if (!this.backend.accounts.some((account) => account.id === id && account.closed === null)) {
			throw new Refusal(422, `There is no account called ${id}`);
		}
		return id;
	}

	private create(body: Body): Answer {
		only(body, [
			...['date', 'payee', 'note', 'amount', 'asset', 'account', 'category', 'to_account']
		]);
		const [category, to] = [text(body, 'category'), text(body, 'to_account')];
		if ((category === null) === (to === null)) {
			throw new Refusal(422, 'Give either a category or a second account');
		}
		const amount = decimal(body, 'amount');
		if (to !== null && amount.startsWith('-')) {
			throw new Refusal(422, "The amount of a move can't be negative");
		}
		const asset = text(body, 'asset') ?? this.backend.main;
		if (asset === null) throw new Refusal(422, 'There is no main asset');
		const other = to === null ? this.knownCategory(category!) : this.ownAccount(to);
		const note = text(body, 'note');
		const entry = [
			`${day(body, 'date')} * ${required(body, 'payee')}${note === null ? '' : ` | ${note}`}`,
			`    ${this.ownAccount(required(body, 'account'))}  ${to === null ? '' : '-'}${amount} ${asset}`,
			`    ${other}`
		].join('\n');
		return this.backend.write(`Add ${required(body, 'payee')}`, () => ({
			status: 201,
			body: this.get(this.add(entry))
		}));
	}

	/** Changes the name of the category, the mark, or both, and no other character. */
	private change(id: string, body: Body): Answer {
		only(body, ['expected', 'category', 'new_category', 'review']);
		const stored = this.expected(id, body);
		const [category, created] = [text(body, 'category'), text(body, 'new_category')];
		if (category !== null && created !== null) throw new Refusal(422, 'Give only one category');
		if (created !== null && !isCategory(created)) {
			throw new Refusal(422, 'A category is under Income or Expenses');
		}
		let changed = stored.text;
		const name = created ?? (category === null ? null : this.knownCategory(category));
		if (name !== null) {
			const parts = this.get(id).postings.filter(({ account }) => !isOwn(account));
			if (parts.length !== 1) throw new Refusal(422, 'It has no single category');
			const { account } = parts[0]!;
			changed = changed.replace(/\n[^]*$/, (lines) =>
				lines.replace(`    ${account}`, `    ${name}`)
			);
		}
		if (body.review !== undefined) {
			if (body.review !== 'reviewed' && body.review !== 'to_review') {
				throw new Refusal(422, 'review is not known');
			}
			const mark = body.review === 'reviewed' ? '*' : '!';
			changed = changed.replace(/^(\S+) (?:[!*] )?/, `$1 ${mark} `);
		}
		return this.backend.write(`Change ${this.get(id).payee}`, () => {
			this.edit(id, changed);
			return { status: 200, body: this.get(id) };
		});
	}

	private markAll(body: Body): Answer {
		only(body, ['q', 'version']);
		if (typeof body.q !== 'string') throw new Refusal(422, 'q must be given');
		if (body.version !== this.versionOf(body.q)) throw new Refusal(409, LIST_CHANGED);
		const found = this.toReview(body.q);
		return this.backend.write(`Mark ${found.length} as reviewed`, () => {
			for (const { id } of found) this.edit(id, this.textOf(id).replace(' ! ', ' * '));
			return { status: 204 };
		});
	}

	/** Reads a text without saving it, and answers also if it can't be read. */
	private readUnsaved(body: Body): Answer {
		only(body, ['text', 'id']);
		if (typeof body.text !== 'string') throw new Refusal(422, 'text must be given');
		this.asked.push(body.text);
		this.askedFor.push(body.id);
		return { status: 200, body: this.readingOf(body.text) };
	}

	private readingOf(whole: string): Reading {
		let found: Transaction;
		try {
			found = read({ id: '', text: whole });
		} catch (refusal) {
			if (!(refusal instanceof Unreadable)) throw refusal;
			const problem = { message: String(refusal.detail), line: refusal.line };
			return { review: null, parts: [], problem };
		}
		const lines = whole.split('\n').flatMap((line, index) => {
			return index > 0 && isPosting(line) ? [{ line: index + 1, said: line.split(';')[0]! }] : [];
		});
		const parts = found.postings.map(({ account, amount }, index) => {
			const { line, said } = lines[index]!;
			const is_new = !this.isKnown(account);
			return { line, account, amounts: [amount], is_rest: !/\S {2,}\S/.test(said), is_new };
		});
		return { review: found.review, parts, problem: null };
	}

	private entry(id: string): Answer | null {
		if (!this.has(id)) return null;
		const place = { file: '2026.journal', line: 12 };
		const recognized_move = this.halves.has(id);
		return { status: 200, body: { id, text: this.textOf(id), ...place, recognized_move } };
	}

	private takeApart(id: string, body: Body): Answer {
		only(body, []);
		this.find(id);
		const halves = this.halves.get(id);
		if (!halves) throw new Refusal(409, NO_MOVE);
		return this.backend.write(`Take apart ${this.get(id).payee}`, () => {
			this.halves.delete(id);
			this.edit(id, halves[0]);
			this.add(halves[1]);
			return { status: 204 };
		});
	}

	private replace(id: string, body: Body): Answer {
		only(body, ['expected', 'text', 'new_categories']);
		this.expected(id, body);
		const entry = required(body, 'text');
		const { accounts, categories } = read({ id, text: entry });
		const added = (body.new_categories ?? []) as string[];
		if (!added.every((name) => isCategory(name) && categories.includes(name))) {
			throw new Refusal(422, 'A new category is under Income or Expenses, and in the text');
		}
		const unknown = [...accounts, ...categories].find(
			(name) => !added.includes(name) && !this.isKnown(name)
		);
		if (unknown) throw new Refusal(422, `There is no account called ${unknown}`);
		return this.backend.write(`Edit ${this.get(id).payee}`, () => {
			this.edit(id, entry);
			return this.entry(id)!;
		});
	}

	private remove(id: string, body: Body): Answer | null {
		if (!this.has(id)) return null;
		only(body, ['expected']);
		const stored = this.expected(id, body);
		return this.backend.write(`Delete ${this.get(id).payee}`, () => {
			this.stored.splice(this.stored.indexOf(stored), 1);
			return { status: 204 };
		});
	}
}
