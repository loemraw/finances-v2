import type { Schemas } from '$lib/api/client';
import { AccountDraft, NEW_BANK } from '../accounts/account-draft.svelte';
import type { Account } from '../accounts/data';
import { needsOwed, type BankAccount, type Connection } from './data';

/** What to do with an account that a bank lists. Each starts by being left out. */
export class AccountChoice {
	/** What the bank last said about it, which another sync may change. */
	at = $state.raw() as BankAccount;
	way = $state<'' | 'new' | 'here'>('');
	readonly draft: AccountDraft;
	/** The id of the account that it already is. */
	account = $state('');
	owed = $state<'' | 'yes' | 'no'>('');
	errors = $state<{ account?: string; owed?: string }>({});

	constructor(
		at: BankAccount,
		banks: string[],
		private readonly connection: Connection
	) {
		this.at = at;
		const bank = withoutMarks(at.bank, /[:;,]/g);
		const known = banks.find((name) => name.toLowerCase() === bank.toLowerCase()) ?? bank;
		// Without any bank yet, the field for it is only typed.
		const isListed = banks.length === 0 || banks.includes(known);
		this.draft = new AccountDraft(isListed ? banks : [...banks, known]);
		const { name, last4 } = nameOf(at);
		const isAlone = !connection.accounts.some(
			(other) =>
				other.id !== at.id &&
				other.bank === at.bank &&
				nameOf(other).name.toLowerCase() === name.toLowerCase()
		);
		// Two of a bank can't have the same name here, so what tells them apart goes into it.
		this.draft.name = isAlone || !last4 ? name : `${name} (${last4})`;
		this.draft.last4 = isAlone ? last4 : '';
		this.draft.bankLast4 = this.draft.last4;
		this.draft.kind = at.kind ?? '';
		if (this.draft.bank === NEW_BANK) {
			this.draft.newBank = known;
		} else {
			this.draft.bank = known;
		}
	}

	/** Whether to ask if its balance is what's owed. */
	asksOwed(accounts: Account[]): boolean {
		if (this.connection.provider === 'plaid') {
			return false; // it always says it the same way
		}
		const kind =
			this.way === 'new'
				? this.draft.kind
				: (accounts.find(({ id }) => id === this.account)?.kind ?? '');
		return this.way !== '' && needsOwed(kind, this.at.balance?.quantity ?? '0');
	}

	validate(accounts: Account[]): boolean {
		this.errors = {
			account: this.way === 'here' && !this.account ? 'Choose which account it is' : undefined,
			owed: this.asksOwed(accounts) && !this.owed ? 'Choose yes or no' : undefined
		};
		const isRight = this.way !== 'new' || this.draft.validate();
		return isRight && !this.errors.account && !this.errors.owed;
	}

	chosen(accounts: Account[]): Schemas['BankAccountIn'] {
		return {
			id: this.at.id,
			owed: this.asksOwed(accounts) ? this.owed === 'yes' : undefined,
			...(this.way === 'new' ? { new: this.draft.created() } : { account: this.account })
		};
	}
}

/** What to call it. Many banks end the name with the account's last digits. */
function nameOf(at: BankAccount): { name: string; last4: string } {
	const name = withoutMarks(at.name, /[:;]/g);
	const [, start, last4] = /^(.+?) ?\((\d{4})\)$/.exec(name) ?? [];
	return { name: start ?? name, last4: at.last4 ?? last4 ?? '' };
}

/** A name as an account or a bank can have it here, without ®, ™ and broken characters. */
function withoutMarks(text: string, marks: RegExp): string {
	return text
		.replace(/[®™\uFFFD]/g, '')
		.replace(marks, ' ')
		.replace(/\s+/g, ' ')
		.trim();
}
