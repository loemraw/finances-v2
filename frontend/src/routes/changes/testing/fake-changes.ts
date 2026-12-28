/**
 * What changed, according to the fake backend. A test says what a period, a day and what
 * changed since look like, and this answers as the spec promises. It adds nothing up, so figures that
 * don't fit together show whether a page does.
 */

import {
	day,
	only,
	Refusal,
	today,
	type Answer,
	type FakeBackend,
	type Total
} from '../../accounts/testing/fake-backend';
import type { Transaction } from '../../transactions/testing/fake-transactions';
import { NO_MAIN } from '../../budgets/testing/fake-budget';

export interface Reason {
	kind: 'income' | 'spending' | 'account' | 'unexplained' | 'added';
	account: string;
	effect: string;
	payees: string[];
	count: number;
	query: string;
}

export interface PriceReason {
	asset: string;
	effect: string;
	quantity: string;
	from_price: string | null;
	to_price: string | null;
	price_change_percent: string | null;
	is_first: boolean;
}

/** What a period came to, without the days and the account it is about. */
export interface Change {
	start: Total;
	end: Total;
	change: Total;
	/** `split` has the payees of transactions whose other parts went both ways, for one account. */
	money: { total: string; reasons: Reason[]; split?: string[] };
	prices: { total: string; reasons: PriceReason[] };
	not_explained: string | null;
}

export interface Day {
	date: string;
	end: Total;
	change: string;
	money: string;
	prices: string;
	not_explained: string | null;
	largest: { kind: Reason['kind'] | 'price' | 'no_price'; name: string; effect: string } | null;
}

/** A transaction, and what happened to it since the day that was asked about. */
export type Since = Transaction & { since: 'added' | 'changed' | 'deleted' };

export interface Later {
	said: string;
	says: string;
	effect: string;
	transactions: Since[];
	others: string;
}

/** The most days that are answered at once. */
export const MOST_DAYS = 370;

export const worth = (value: string | null, missing: string[] = []): Total => ({ value, missing });

/** The day so many days after another one, or before it. */
export function dayAfter(date: string, count: number): string {
	const moment = new Date(`${date}T12:00:00Z`);
	moment.setUTCDate(moment.getUTCDate() + count);
	return moment.toISOString().slice(0, 10);
}

/** Nothing happened, which is also what a test gets that says nothing about a period. */
const QUIET: Change = {
	start: worth('1000'),
	end: worth('1000'),
	change: worth('0'),
	money: { total: '0', reasons: [] },
	prices: { total: '0', reasons: [] },
	not_explained: null
};

export class FakeChanges {
	private periods = new Map<string, Change>();
	private days = new Map<string, Partial<Day>>();
	private late = new Map<string, Later>();

	constructor(private readonly backend: FakeBackend) {
		backend.serve([
			['GET', /^\/api\/changes$/, (query) => this.period(query)],
			['GET', /^\/api\/changes\/days$/, (query) => this.list(query)],
			['GET', /^\/api\/changes\/later$/, (query) => this.later(query)]
		]);
	}

	/** Says what happened between the ends of two days, to the net worth or to one account. */
	between(from: string, to: string, says: Partial<Change>, account: string | null = null): void {
		this.periods.set(`${from} ${to} ${account}`, { ...QUIET, ...says });
	}

	/** Says what happened on one day. Every other one ends with 1,000. */
	on(date: string, says: Partial<Day>, account: string | null = null): void {
		this.days.set(`${date} ${account}`, says);
	}

	/** Says what changed after the end of a day, from that day or before it. */
	changedSince(date: string, says: Later): void {
		this.late.set(date, says);
	}

	/** How a reason's transactions are searched for, with characters an address has to encode. */
	queryOf(account: string, from: string, to: string): string {
		return `date:${dayAfter(from, 1)}..${dayAfter(to, 1)} any:"acct:^${account}(:|$)" & +`;
	}

	// Answering

	private expectMain(): void {
		if (this.backend.main === null) throw new Refusal(409, NO_MAIN);
	}

	private accountIn(query: URLSearchParams): string | null {
		const id = query.get('account') || null;
		if (id !== null && !this.backend.accounts.some((account) => account.id === id)) {
			throw new Refusal(422, `There is no account called ${id}`);
		}
		return id;
	}

	private read(query: URLSearchParams, name: string): string {
		return day(Object.fromEntries(query), name);
	}

	private lastDay(query: URLSearchParams): string {
		const to = this.read(query, 'to');
		if (to > (this.backend.serverDay ?? today())) throw new Refusal(422, `${to} is after today`);
		return to;
	}

	private period(query: URLSearchParams): Answer {
		only(Object.fromEntries(query), ['from', 'to', 'account']);
		this.expectMain();
		const [from, to] = [this.read(query, 'from'), this.lastDay(query)];
		const account = this.accountIn(query);
		if (from >= to) throw new Refusal(422, `${from} isn't before ${to}`);
		const says = this.periods.get(`${from} ${to} ${account}`) ?? QUIET;
		const money = { split: [], ...says.money };
		return { status: 200, body: { from, to, account, ...says, money } };
	}

	private list(query: URLSearchParams): Answer {
		only(Object.fromEntries(query), ['to', 'days', 'account']);
		this.expectMain();
		const [to, account] = [this.lastDay(query), this.accountIn(query)];
		const count = Number(query.get('days'));
		if (!Number.isInteger(count) || count < 1 || count > MOST_DAYS) {
			throw new Refusal(422, `days must be from 1 to ${MOST_DAYS}`);
		}
		const days = Array.from({ length: count }, (_, index): Day => {
			const date = dayAfter(to, -index);
			const quiet = { change: '0', money: '0', prices: '0', not_explained: null, largest: null };
			return { date, end: worth('1000'), ...quiet, ...this.days.get(`${date} ${account}`) };
		});
		return { status: 200, body: { days } };
	}

	private later(query: URLSearchParams): Answer {
		only(Object.fromEntries(query), ['day']);
		this.expectMain();
		return { status: 200, body: this.late.get(this.read(query, 'day')) ?? null };
	}
}
