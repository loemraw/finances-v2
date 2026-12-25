import type { Account } from './data';

export const NO_BANK = '';
/** Not a name that a bank can have, because the backend trims those. */
export const NEW_BANK = ' new';

/** What someone has typed about an account itself. */
export class AccountDraft {
	name = $state('');
	/** The chosen bank, NO_BANK or NEW_BANK. */
	bank = $state(NO_BANK);
	newBank = $state('');
	mask = $state('');
	notes = $state('');
	errors = $state<{ name?: string; bank?: string; mask?: string }>({});
	/** The banks to choose from. Without any, the bank is only typed. */
	readonly banks: string[];
	readonly #storedMask: string;

	constructor(banks: string[], account?: Account) {
		this.banks = banks;
		this.name = account?.name ?? '';
		this.bank = banks.length === 0 ? NEW_BANK : (account?.institution_name ?? NO_BANK);
		this.#storedMask = this.mask = account?.mask ?? '';
		this.notes = account?.notes ?? '';
	}

	validate(): boolean {
		const mask = this.mask.trim();
		this.errors = {
			name: this.name.trim() ? undefined : 'Enter a name',
			bank:
				this.banks.length > 0 && this.bank === NEW_BANK && !this.newBank.trim()
					? "Enter the bank's name"
					: undefined,
			// A bank can supply something other than four digits, which is fine to keep.
			mask:
				!mask || mask === this.#storedMask || /^\d{4}$/.test(mask)
					? undefined
					: 'Enter only the last 4 digits'
		};
		return Object.values(this.errors).every((error) => error === undefined);
	}

	values() {
		return {
			name: this.name.trim(),
			institution_name: (this.bank === NEW_BANK ? this.newBank.trim() : this.bank) || null,
			mask: this.mask.trim() || null,
			notes: this.notes.trim() || null
		};
	}
}
