<script lang="ts">
	import { onDestroy } from 'svelte';
	import { api, unwrap } from '$lib/api/client';
	import { NUMBER_MESSAGE, parseAmount, today } from '$lib/input';
	import { goOn } from '$lib/moves';
	import {
		Button,
		focusFirstInvalid,
		Notice,
		Reason,
		SavingNote,
		SelectField,
		TextField
	} from '$lib/ui';
	import type { Account } from '../../accounts/data';
	import {
		describeOutcome,
		groupCategories,
		nameOf,
		readFailure,
		titleOf,
		type Names
	} from '../data';
	import { refreshAfter } from '../shown';
	import { tellFailure } from '../unsaved.svelte';

	interface Props {
		/** What amounts are in. */
		main: string;
		names: Names;
		/** The accounts that aren't archived. */
		active: Account[];
	}

	let { main, names, active }: Props = $props();

	const CHOOSE = { value: '', label: 'Choose…' };

	const accounts = $derived(active.map(({ id }) => ({ value: id, label: nameOf(id, names) })));
	const targets = $derived([
		CHOOSE,
		...groupCategories(names),
		{ label: 'Move to', options: accounts }
	]);

	let date = $state(today());
	let payee = $state('');
	let amount = $state('');
	let account = $state('');
	let target = $state('');
	let note = $state('');
	let errors = $state<Partial<Record<'date' | 'payee' | 'amount' | 'account' | 'target', string>>>(
		{}
	);
	let error = $state<string | null>(null);
	let saving = $state(false);
	let form: HTMLFormElement | undefined = $state();
	let isGone = false;

	const isMove = $derived(names.accounts.has(target));

	/** The change in the account, or null if what's typed isn't one. */
	function readChange(): string | null {
		const [, sign = '', digits = ''] = /^([-+\u2212]?)\s*(.*)$/.exec(amount.trim()) ?? [];
		const size = parseAmount(digits);
		if (size === null || size === '0') {
			return null;
		}
		const isOut = sign ? sign !== '+' : target.startsWith('Expenses:');
		return isOut ? `-${size}` : size;
	}

	function check(change: string | null) {
		errors = {};
		if (!date) {
			errors.date = 'Enter a date';
		}
		if (!payee.trim()) {
			errors.payee = 'Enter a payee';
		}
		if (!amount.trim()) {
			errors.amount = 'Enter an amount';
		} else if (change === null) {
			errors.amount = NUMBER_MESSAGE;
		} else if (isMove && change.startsWith('-')) {
			errors.amount = 'A move has no minus sign. Switch the accounts instead.';
		}
		if (!account) {
			errors.account = 'Choose an account';
		}
		if (!target) {
			errors.target = 'Choose a category or an account';
		} else if (target === account) {
			errors.target = 'Choose a different account';
		}
	}

	async function save(event: SubmitEvent) {
		event.preventDefault();
		if (saving) {
			return;
		}
		const change = readChange();
		check(change);
		if (change === null || Object.keys(errors).length > 0) {
			void focusFirstInvalid(form);
			return;
		}
		saving = true;
		error = null;
		const title = titleOf({ payee: payee.trim(), date });
		try {
			await unwrap(
				api.POST('/api/transactions', {
					body: {
						date,
						payee: payee.trim(),
						note: note.trim() || null,
						amount: change,
						account,
						...(isMove ? { to_account: target } : { category: target })
					}
				})
			);
		} catch (err) {
			const failure = readFailure(err);
			tellFailure(isGone, { title, done: 'added' }, failure, (reason) => (error = reason));
			if (failure.isUnclear) {
				void refreshAfter(describeOutcome(failure));
			}
			saving = false;
			return;
		}
		// For someone who has gone to the list already.
		void refreshAfter(`${title} is added.`);
		// Still saving until the next page opens, so another click cannot add it again.
		if (!isGone) {
			await goOn('/transactions');
		}
	}

	onDestroy(() => {
		isGone = true;
	});
</script>

<form class="ui-form" novalidate onsubmit={save} bind:this={form}>
	<div class="ui-form__row">
		<TextField label="Date" type="date" bind:value={date} error={errors.date} />
		<TextField
			label="Payee"
			class="ui-field--grow"
			maxlength={200}
			bind:value={payee}
			error={errors.payee}
		/>
	</div>
	<TextField
		label="Amount"
		mono
		bind:value={amount}
		error={errors.amount}
		hint="In {main}. Just the number: the category says whether it's money out or in. Start with + for a refund."
	/>
	<div class="ui-form__row">
		<SelectField
			label="Account"
			class="ui-field--grow"
			options={[CHOOSE, ...accounts]}
			bind:value={account}
			error={errors.account}
		/>
		<SelectField
			label="Category or account"
			class="ui-field--grow"
			options={targets}
			bind:value={target}
			error={errors.target}
			hint="Choose another account to move money there."
		/>
	</div>
	<TextField label="Note" qualifier="optional" maxlength={500} bind:value={note} />
	{#if error}
		<Notice tone="error"><Reason reason={error} /></Notice>
	{/if}
	<div class="ui-form__actions">
		<Button type="submit" variant="primary">Add</Button>
		<Button disabled={saving} onclick={() => goOn('/transactions')}>Cancel</Button>
		<SavingNote {saving} />
	</div>
</form>
