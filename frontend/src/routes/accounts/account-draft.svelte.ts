import type { Schemas } from '$lib/api/client';
import type { Account, Kind } from './data';

export const NO_BANK = '';
/** Not a name that a bank can have, because the backend trims those. */
export const NEW_BANK = ' new';

/** The budget shows the account on a line of its own. */
export const OWN_LINE = '';

/** What someone has typed about an account itself. */
export class AccountDraft {
	name = $state('');
	/** The chosen bank, NO_BANK or NEW_BANK. */
	bank = $state(NO_BANK);
	newBank = $state('');
	last4 = $state('');
	/** Asked once, when the account is added. */
	kind = $state<Kind | ''>('');
	isEveryday = $state(false);
	/** The category to show it under in the budget, or OWN_LINE. */
	budgetUnder = $state(OWN_LINE);
	errors = $state<{ name?: string; bank?: string; last4?: string; kind?: string }>({});
	/** The banks to choose from. Without any, the bank is only typed. */
	readonly banks: string[];
	readonly account: Account | undefined;
	/** A bank can say something other than four digits, which is fine to keep. */
	bankLast4: string | null;

	constructor(banks: string[], account?: Account) {
		this.banks = banks;
		this.account = account;
		this.name = account?.name ?? '';
		this.bank = banks.length === 0 ? NEW_BANK : (account?.bank ?? NO_BANK);
		this.bankLast4 = account?.last4 ?? null;
		this.last4 = this.bankLast4 ?? '';
		this.isEveryday = account?.everyday ?? false;
		this.budgetUnder = account?.budget_under ?? OWN_LINE;
	}

	validate(): boolean {
		const last4 = this.last4.trim();
		this.errors = {
			name: this.name.trim() ? undefined : 'Enter a name',
			bank:
				this.banks.length > 0 && this.bank === NEW_BANK && !this.newBank.trim()
					? "Enter the bank's name"
					: undefined,
			last4:
				!last4 || last4 === this.bankLast4 || /^\d{4}$/.test(last4)
					? undefined
					: 'Enter only the last 4 digits',
			kind: this.account || this.kind ? undefined : 'Choose what it is'
		};
		return Object.values(this.errors).every((error) => error === undefined);
	}

	/** What to create. */
	created(): Schemas['AccountCreateIn'] {
		return { ...this.#typed(), kind: this.kind || 'other' };
	}

	/** What to change: only what is different, so that nothing else is touched. */
	changes(): Schemas['AccountUpdateIn'] {
		const typed = { ...this.#typed(), everyday: this.isEveryday };
		const account = this.account;
		const changed: Schemas['AccountUpdateIn'] = Object.fromEntries(
			Object.entries(typed).filter(([key, value]) => value !== account?.[key as keyof typeof typed])
		);
		// The budget shows an everyday account nowhere, so nobody was asked.
		if (!this.isEveryday && this.budgetUnder !== (account?.budget_under ?? OWN_LINE)) {
			changed.budget_under = this.budgetUnder || null;
		}
		return changed;
	}

	#typed() {
		return {
			name: this.name.trim(),
			bank: (this.bank === NEW_BANK ? this.newBank.trim() : this.bank) || null,
			last4: this.last4.trim() || null
		};
	}
}
