<script lang="ts">
	import { onDestroy, untrack } from 'svelte';
	import { reasonFor, type Schemas } from '$lib/api/client';
	import { dayOf, isPastOrToday, today } from '$lib/input';
	import { Button, focusFirstInvalid, Notice, SelectField, TextField } from '$lib/ui';
	import AccountFields from '../accounts/AccountFields.svelte';
	import type { Account } from '../accounts/data';
	import { AccountChoice } from './account-choice.svelte';
	import BankBalance from './BankBalance.svelte';
	import {
		canBeHere,
		nameAtBank,
		problemAt,
		tellApart,
		type BankAccount,
		type Connection
	} from './data';
	import ProblemNotice from './ProblemNotice.svelte';

	interface Props {
		/** The accounts at the bank that are left out. */
		left: BankAccount[];
		connection: Connection;
		/** The accounts in the books that no bank lists. */
		free: Account[];
		banks: string[];
		busy: boolean;
		/** Raises if it's refused, and then everything stays as it was chosen. */
		onbring: (body: Schemas['BankAccountsIn']) => Promise<void>;
		/** Whether anything is chosen. */
		isFilledIn: boolean;
		oncancel?: () => void;
	}

	let {
		left,
		connection,
		free,
		banks,
		busy,
		onbring,
		isFilledIn = $bindable(),
		oncancel
	}: Props = $props();

	const NINETY_DAYS = 90 * 24 * 60 * 60 * 1000;

	let choices = $state.raw<AccountChoice[]>([]);
	let since = $state(dayOf(new Date(Date.now() - NINETY_DAYS)));
	let sinceError = $state<string | undefined>();
	let error = $state<string | null>(null);
	let form: HTMLFormElement | undefined = $state();
	let bringing = $state(false);
	let isGone = false;

	$effect.pre(() => {
		const before = untrack(() => new Map(choices.map((choice) => [choice.at.id, choice])));
		// What was filled in stays, also when others have come in.
		choices = left.map((at) => {
			const choice = before.get(at.id) ?? new AccountChoice(at, banks, connection);
			choice.at = at;
			if (!canBeHere(at)) {
				choice.way = ''; // it has no picker any more
			}
			return choice;
		});
	});

	const lastSync = $derived(connection.last_sync?.at);
	$effect(() => {
		// The answer may have failed to arrive, and what came of it shows after all.
		if (lastSync) {
			error = null;
		}
	});

	const id = $props.id();
	const rows = $derived(
		choices.map((choice) => ({
			choice,
			name: nameAtBank(choice.at, connection.accounts),
			bank: choice.at.bank
		}))
	);
	const names = $derived(tellApart(rows));
	const freeNames = $derived(tellApart(free));
	const chosen = $derived(choices.filter((choice) => choice.way !== ''));
	$effect(() => {
		isFilledIn = chosen.length > 0;
	});
	const isWaiting = $derived(connection.waiting_for_history);

	async function bring(event: SubmitEvent) {
		event.preventDefault();
		if (busy || bringing || chosen.length === 0) {
			return;
		}
		error = null;
		sinceError = isPastOrToday(since) ? undefined : "Choose a date that isn't in the future";
		const areRight = chosen.map((choice) => choice.validate(free)).every(Boolean);
		if (!areRight || sinceError) {
			void focusFirstInvalid(form);
			return;
		}
		bringing = true;
		try {
			await onbring({ since, accounts: chosen.map((choice) => choice.chosen(free)) });
		} catch (err) {
			if (!isGone) {
				error = reasonFor(err);
			}
		}
		bringing = false;
	}

	onDestroy(() => {
		isGone = true;
		isFilledIn = false;
	});
</script>

<form
	class="ui-panel"
	aria-labelledby="{id}-title"
	novalidate
	tabindex="-1"
	data-bring-in
	onsubmit={bring}
	bind:this={form}
>
	<fieldset class="ui-form" disabled={bringing || isWaiting}>
		<h3 id="{id}-title" class="ui-panel__title">Accounts to bring in</h3>
		<ul class="ui-rows">
			{#each rows as row (row.choice.at.id)}
				{@const { choice } = row}
				{@const { at, draft } = choice}
				{@const name = names.get(row) ?? row.name}
				{@const problem = problemAt(at, connection)}
				<li class="ui-rows__item">
					<div class="ui-stack" role="group" aria-label={name}>
						<div class="ui-rows__line">
							{#if !canBeHere(at)}
								<span>{name}</span>
							{:else}
								<SelectField
									label={name}
									options={[
										{ value: '', label: 'Leave it out' },
										{ value: 'new', label: 'Add it' },
										{ value: 'here', label: "It's already here" }
									]}
									bind:value={choice.way}
								/>
							{/if}
							<BankBalance {at} />
						</div>
						{#if problem}
							<ProblemNotice {problem} />
						{/if}
						{#if choice.way === 'new'}
							<AccountFields {draft} />
						{:else if choice.way === 'here'}
							<SelectField
								label="Which account?"
								options={[
									{ value: '', label: 'Choose…' },
									...free.map((account) => ({
										value: account.id,
										label: freeNames.get(account) ?? account.name
									}))
								]}
								bind:value={choice.account}
								error={choice.errors.account}
							/>
						{/if}
						{#if choice.asksOwed(free)}
							<SelectField
								label="Is this what you owe?"
								hint="Some banks give what you owe as a positive number, and others what they owe you."
								options={[
									{ value: '', label: 'Choose…' },
									{ value: 'yes', label: 'Yes' },
									{ value: 'no', label: 'No' }
								]}
								bind:value={choice.owed}
								error={choice.errors.owed}
							/>
						{/if}
					</div>
				</li>
			{/each}
		</ul>
		{#if choices.some(({ at }) => canBeHere(at))}
			<TextField
				label="Bring in transactions since"
				type="date"
				max={today()}
				bind:value={since}
				error={sinceError}
			/>
			{#if error}
				<Notice tone="error">{error}</Notice>
			{/if}
			<div class="ui-form__actions">
				<Button type="submit" variant="primary" disabled={busy || bringing || chosen.length === 0}>
					Bring in
				</Button>
				{#if oncancel}
					<Button onclick={oncancel}>Cancel</Button>
				{/if}
				<span class="ui-form__saving" aria-live="polite">
					{bringing && !isWaiting ? 'Bringing in…' : ''}
				</span>
			</div>
		{/if}
	</fieldset>
</form>
