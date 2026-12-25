import type { Account } from './data';

/** What someone has typed about an account itself. */
export class AccountDraft {
	name = $state('');
	bank = $state('');
	mask = $state('');
	notes = $state('');
	errors = $state<{ name?: string; mask?: string }>({});
	readonly #storedMask: string;

	constructor(account?: Account) {
		this.name = account?.name ?? '';
		this.bank = account?.institution_name ?? '';
		this.#storedMask = this.mask = account?.mask ?? '';
		this.notes = account?.notes ?? '';
	}

	validate(): boolean {
		const mask = this.mask.trim();
		this.errors = {
			name: this.name.trim() ? undefined : 'Enter a name',
			// A bank can supply something other than four digits, which is fine to keep.
			mask:
				!mask || mask === this.#storedMask || /^\d{4}$/.test(mask)
					? undefined
					: 'Enter only the last 4 digits'
		};
		return !this.errors.name && !this.errors.mask;
	}

	values() {
		return {
			name: this.name.trim(),
			institution_name: this.bank.trim() || null,
			mask: this.mask.trim() || null
		};
	}
}
