<script lang="ts">
	import { onDestroy, onMount } from 'svelte';
	import { navigating } from '$app/state';
	import { api, unwrap } from '$lib/api/client';
	import { NUMBER_MESSAGE, parseAmount } from '$lib/input';
	import { goOn } from '$lib/moves';
	import { searchAddress, transactionSearch } from '$lib/navigation';
	import {
		Button,
		focusFirstInvalid,
		Notice,
		Reason,
		SavingNote,
		SelectField,
		startOn,
		TextField
	} from '$lib/ui';
	import type { Account } from '../../accounts/data';
	import { groupCategories, nameOf, outcomeOf, readFailure, titleOf, type Names } from '../data';
	import KeptNotice from '../KeptNotice.svelte';
	import { comeBackWith, refreshAfter, type Outcome } from '../shown';
	import { tellFailure } from '../unsaved.svelte';
	import { clearForm, hasTyped, holdForm, form as kept, settleForm } from './form.svelte';

	interface Props {
		/** What amounts are in. */
		main: string;
		names: Names;
		/** The accounts that aren't archived. */
		active: Account[];
		/** The address of the list. */
		back: string;
	}

	let { main, names, active, back }: Props = $props();

	/** Trying again could add it twice, so this doesn't say to. */
	const UNCLEAR =
		"The app didn't answer, so it isn't clear whether this was saved. Look for it before you add it again.";
	const CHOOSE = { value: '', label: 'Choose…' };

	const accounts = $derived(active.map(({ id }) => ({ value: id, label: nameOf(id, names) })));
	const targets = $derived([
		CHOOSE,
		...groupCategories(names),
		{ label: 'Move to', options: accounts }
	]);

	let errors = $state<Partial<Record<'date' | 'payee' | 'amount' | 'account' | 'target', string>>>(
		{}
	);
	let error = $state<string | null>(null);
	/** The search for one that may have been added. */
	let doubtful = $state<string | null>(null);
	/** It was typed before someone went to another page. */
	let isRestored = $state(hasTyped());
	let form: HTMLFormElement | undefined = $state();
	let isGone = false;

	const fields = $derived(kept.fields);
	const isMove = $derived(names.accounts.has(fields.target));

	/** Whether a bank brings in what happens in an account, so that adding it would double it. */
	function warnAbout(id: string): string | undefined {
		const chosen = active.find((one) => one.id === id);
		const isSynced = chosen?.everyday && (chosen.bank_says ?? chosen.bank_problem);
		return isSynced
			? `${chosen.bank ?? 'Its bank'} brings in this account's transactions by itself.`
			: undefined;
	}

	/** The change in the account, or null if what's typed isn't one. */
	function readChange(): string | null {
		const [, sign = '', digits = ''] = /^([-+\u2212]?)\s*(.*)$/.exec(fields.amount.trim()) ?? [];
		const size = parseAmount(digits);
		if (size === null || size === '0') {
			return null;
		}
		const isOut = sign ? sign !== '+' : fields.target.startsWith('Expenses:');
		return isOut ? `-${size}` : size;
	}

	function check(change: string | null) {
		const { date, payee, amount, account, target } = fields;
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
		if (kept.isSaving) {
			return;
		}
		const change = readChange();
		check(change);
		if (change === null || Object.keys(errors).length > 0) {
			void focusFirstInvalid(form);
			return;
		}
		kept.isSaving = true;
		error = doubtful = null;
		const sent = $state.snapshot(fields);
		const { date, payee, note, account, target } = sent;
		const search = transactionSearch({ date, payee: payee.trim() });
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
			if (failure.isUnclear) {
				failure.reason = UNCLEAR;
				void refreshAfter(outcomeOf(failure));
			}
			tellFailure(isGone, { title, done: 'added' }, failure, ({ reason }) => {
				error = reason;
				doubtful = failure.isUnclear ? search : null;
			});
			kept.isSaving = false;
			return;
		}
		settleForm(sent);
		// For someone who has gone to the list already.
		const outcome: Outcome = { text: `Added ${title}`, isSaved: true, search };
		void refreshAfter(outcome);
		// Still saving until the next page opens, so another click cannot add it again.
		if (!isGone) {
			await leave(outcome);
		}
		kept.isSaving = false;
	}

	async function cancel() {
		clearForm();
		await leave(null);
	}

	function startOver() {
		clearForm();
		errors = {};
		error = doubtful = null;
		isRestored = false;
		form?.querySelector('input')?.focus();
	}

	async function leave(outcome: Outcome | null) {
		if (!navigating.to) {
			comeBackWith(outcome);
		}
		await goOn(back);
	}

	onMount(() => {
		if (!hasTyped()) {
			// It may have been another day when the form was last open.
			clearForm();
		}
		startOn(form?.querySelector('input'));
	});

	$effect(() => {
		void $state.snapshot(fields);
		holdForm();
	});

	onDestroy(() => {
		isGone = true;
	});
</script>

<form class="ui-form" novalidate onsubmit={save} bind:this={form}>
	{#if isRestored && hasTyped()}
		<KeptNotice disabled={kept.isSaving} onstartover={startOver} />
	{/if}
	<div class="ui-form__row">
		<TextField label="Date" type="date" bind:value={kept.fields.date} error={errors.date} />
		<TextField
			label="Payee"
			class="ui-field--grow"
			maxlength={200}
			bind:value={kept.fields.payee}
			error={errors.payee}
		/>
	</div>
	<TextField
		label="Amount"
		mono
		bind:value={kept.fields.amount}
		error={errors.amount}
		hint="In {main}. Just the number: the category says whether it's money out or in. Start with + for a refund."
	/>
	<div class="ui-form__row">
		<SelectField
			label="Account"
			class="ui-field--grow"
			options={[CHOOSE, ...accounts]}
			bind:value={kept.fields.account}
			error={errors.account}
			hint={warnAbout(fields.account)}
		/>
		<SelectField
			label="Category or account"
			class="ui-field--grow"
			options={targets}
			bind:value={kept.fields.target}
			error={errors.target}
			hint={warnAbout(fields.target) ?? 'Choose another account to move money there.'}
		/>
	</div>
	<TextField label="Note" qualifier="optional" maxlength={500} bind:value={kept.fields.note} />
	{#if error}
		<Notice tone="error">
			<Reason reason={error} />
			{#if doubtful}
				<!-- Next to this page, which keeps what was typed. -->
				<p>
					<a class="ui-inline-link" href={searchAddress(doubtful)} target="_blank">Look for it</a>
				</p>
			{/if}
		</Notice>
	{/if}
	<div class="ui-form__actions">
		<Button type="submit" variant="primary">Add</Button>
		<Button disabled={kept.isSaving} onclick={cancel}>Cancel</Button>
		<SavingNote saving={kept.isSaving} />
	</div>
</form>
