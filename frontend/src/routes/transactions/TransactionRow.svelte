<script lang="ts">
	import { onDestroy, tick } from 'svelte';
	import { api, unwrap, type Schemas } from '$lib/api/client';
	import { formatDate, formatMoney } from '$lib/format';
	import { Button, focusLost, Notice, SavingNote, SelectField, type SelectGroup } from '$lib/ui';
	import {
		categoryToChoose,
		countParts,
		describeAccounts,
		describeChange,
		DIRECTIONS,
		nameOf,
		outcomeOf,
		readFailure,
		titleOf,
		type Names,
		type Transaction
	} from './data';
	import { keptText } from './kept.svelte';
	import NewCategoryForm from './NewCategoryForm.svelte';
	import SaveFailure from './SaveFailure.svelte';
	import type { Outcome } from './shown';
	import TransactionDetails from './TransactionDetails.svelte';
	import { tellFailure, type Told } from './unsaved.svelte';

	interface Props {
		transaction: Transaction;
		names: Names;
		/** The choices for a category. */
		groups: SelectGroup[];
		/** What the part that counts for a figure is in, if the list was opened from one. */
		main?: string | null;
		/** Nothing can be saved, because the page shows the books from before a save. */
		disabled: boolean;
		/** How many rows are saving, this one included. */
		rowsSaving: number;
		/** Load the page again, and say what was saved. */
		onsaved: (outcome: Outcome) => Promise<void>;
	}

	let {
		transaction,
		names,
		groups,
		main = null,
		disabled,
		rowsSaving = $bindable(),
		onsaved
	}: Props = $props();

	const NEW = 'new';
	const CHANGED = {
		what: "This changed since you opened it, so your change wasn't saved.",
		reason: 'Check it and try again.'
	};

	const id = $derived(transaction.id);
	const title = $derived(titleOf(transaction));
	const payee = $derived(transaction.payee || 'No payee');
	const isToReview = $derived(transaction.review === 'to_review');
	const category = $derived(categoryToChoose(transaction));
	const options = $derived.by(() => {
		// Such as the other side of an opening balance.
		const isElsewhere = category !== null && !names.categories.includes(category);
		return [
			...(isElsewhere ? [{ value: category, label: nameOf(category, names) }] : []),
			...groups,
			{ value: NEW, label: 'Something new…' }
		];
	});

	/** What was chosen and isn't in the books yet. */
	let chosen = $state<string | null>(null);
	let isNaming = $state(false);
	let isOpen = $state(false);
	let saving = $state(false);
	/** Why the last save failed, and the text that the transaction had then. */
	let failed = $state.raw<{ told: Told; text: string } | null>(null);
	/** Why saving or deleting in the details failed. */
	let problem = $state<string | null>(null);
	/** Another text means that saving it has worked since. */
	const error = $derived(failed?.text === transaction.text ? failed.told : null);
	let row: HTMLTableRowElement | undefined = $state();
	/** The save that's running. It gives the new text of the transaction, or null if it failed. */
	let running: Promise<string | null> | null = null;
	/** A category is being saved, or waits for another save of this row. */
	let isChoosing = false;
	let isGone = false;

	/** Count a save, so that nothing starts that would get in its way. */
	async function track<T>(save: () => Promise<T>): Promise<T> {
		rowsSaving += 1;
		try {
			return await save();
		} finally {
			rowsSaving -= 1;
		}
	}

	/**
	 * Save a change to the text that someone saw when they made it. Returns the new text. If it
	 * failed that's null, and the row says why, or the page does if the row is gone.
	 */
	async function change(
		body: Omit<Schemas['TransactionUpdateIn'], 'expected'>,
		expected: string,
		saved: string,
		describeAttempt: () => string
	): Promise<string | null> {
		failed = null;
		saving = true;
		running = track(async () => {
			let text: string;
			try {
				({ text } = await unwrap(
					api.PATCH('/api/transactions/{entry_id}', {
						params: { path: { entry_id: id } },
						body: { expected, ...body }
					})
				));
			} catch (err) {
				const failure = readFailure(err);
				if (failure.isStale || failure.isUnclear) {
					await onsaved({ ...outcomeOf(failure), isNewCategory: body.new_category != null });
				}
				const attempt = { title, done: describeAttempt() };
				tellFailure(isGone, attempt, failure, (told) => {
					failed = { told: failure.isStale ? CHANGED : told, text: transaction.text };
				});
				return null;
			}
			problem = null;
			await onsaved({ text: saved, isSaved: true, isNewCategory: body.new_category != null });
			return text;
		});
		const text = await running;
		running = null;
		saving = false;
		return text;
	}

	async function choose(value: string) {
		isNaming = value === NEW;
		if (isNaming) {
			return;
		}
		chosen = value;
		if (isChoosing) {
			// The one that's being saved goes on with this one.
			return;
		}
		isChoosing = true;
		// What this row saves itself in the meantime is no surprise to anyone.
		const seen = transaction.text;
		let expected = (await running) ?? seen;
		let wanted: string | null = null;
		while (chosen !== null && chosen !== wanted) {
			wanted = chosen;
			const text = await change(
				{ category: wanted, review: 'reviewed' },
				expected,
				`${payee} is now in ${nameOf(wanted, names)}`,
				// What was chosen last, which may be after this save started.
				() => `changed to "${nameOf(chosen ?? value, names)}"`
			);
			if (text === null) {
				break;
			}
			expected = text;
		}
		// From here on the picker shows what's in the books.
		chosen = null;
		isChoosing = false;
	}

	async function addCategory(name: string): Promise<void> {
		const text = await change(
			{ new_category: name, review: 'reviewed' },
			transaction.text,
			`${payee} is now in ${nameOf(name, names)}`,
			() => `changed to "${nameOf(name, names)}"`
		);
		if (text !== null) {
			await stopNaming();
		}
	}

	async function stopNaming() {
		isNaming = false;
		failed = null;
		await focusOn('select');
	}

	async function markReviewed() {
		if (!saving) {
			const attempt = () => 'marked as reviewed';
			await change({ review: 'reviewed' }, transaction.text, `${payee} is reviewed`, attempt);
			// A button that can't be pressed loses the focus.
			await focusLost(() => row?.querySelector<HTMLElement>('[data-mark]'));
		}
	}

	async function close() {
		isOpen = false;
		await focusOn('[data-details]');
	}

	async function focusOn(selector: string) {
		await tick();
		row?.querySelector<HTMLElement>(selector)?.focus();
	}

	onDestroy(() => {
		isGone = true;
	});

	const uid = $props.id();
	const amounts = $derived(describeChange(transaction));
	/** What counts for the figure that the list was opened from, if that isn't all of it. */
	const part = $derived.by(() => {
		const counted = transaction.counted == null ? null : formatMoney(transaction.counted, main);
		return amounts.length === 1 && amounts[0] === counted ? null : counted;
	});
	/** What a new category starts as. It's likely like the one it replaces: a refund stays one. */
	const direction = $derived.by(() => {
		const root = category?.split(':')[0];
		return (
			DIRECTIONS.find(({ value }) => value === root)?.value ??
			(transaction.kind === 'income' ? 'Income' : 'Expenses')
		);
	});
</script>

<tr data-transaction={id} bind:this={row}>
	<td class="ui-table__date" data-fold="detail">{formatDate(transaction.date)}</td>
	<td data-fold="main">
		<span id="{uid}-payee">{payee}</span>
		{#if isToReview && !saving}
			<span class="ui-table__tag ui-table__warning">To review</span>
		{/if}
		<SavingNote
			{saving}
			class={isToReview ? 'ui-table__tag' : 'ui-table__tag ui-table__tag--over'}
		/>
		{#if !isOpen && keptText(id)}
			<span class="ui-table__tag">Not saved</span>
		{/if}
		{#if transaction.upcoming}
			<span class="ui-table__tag">Upcoming</span>
		{/if}
		{#if transaction.note}
			<span class="ui-table__comment">{transaction.note}</span>
		{/if}
	</td>
	<td class="ui-table__category" data-fold="category">
		{#if category !== null && id}
			<SelectField
				label="Category for {title}"
				labelHidden
				{options}
				{disabled}
				value={isNaming ? NEW : (chosen ?? category)}
				onchoose={(value) => void choose(value)}
			/>
		{:else if transaction.categories.length > 1}
			Split, {countParts(transaction)} parts
		{:else if transaction.kind !== 'move' && transaction.kind !== 'trade'}
			{transaction.categories.map((name) => nameOf(name, names)).join('')}
		{/if}
	</td>
	<td class="ui-table__account" data-fold="account">{describeAccounts(transaction, names)}</td>
	<td class="ui-table__number" data-fold="figure">
		{#each amounts as amount, index (index)}
			<div>{amount}</div>
		{/each}
		{#if part !== null}
			<span class="ui-table__note">
				counts as <span class="ui-amount">{part}</span> here
			</span>
		{/if}
	</td>
	<td class="ui-table__action" data-fold="action" data-wide={isToReview ? 'true' : undefined}>
		{#if id}
			<div class="ui-table__buttons">
				{#if isToReview}
					<Button
						aria-describedby="{uid}-payee"
						data-mark
						disabled={disabled || saving}
						onclick={markReviewed}>Mark as reviewed</Button
					>
				{/if}
				<Button
					aria-label="Details of {title}"
					aria-expanded={isOpen}
					data-details
					onclick={() => (isOpen = !isOpen)}>Details</Button
				>
			</div>
		{/if}
	</td>
</tr>
{#if error}
	<tr class="ui-table__more" data-transaction={id}>
		<td colspan="6" data-fold="all">
			<Notice tone="error"><SaveFailure {...error} /></Notice>
		</td>
	</tr>
{/if}
{#if isNaming}
	<tr class="ui-table__more" data-transaction={id}>
		<td colspan="6" data-fold="all">
			<NewCategoryForm
				{title}
				{direction}
				{saving}
				{disabled}
				onsave={addCategory}
				oncancel={stopNaming}
			/>
		</td>
	</tr>
{/if}
{#if isOpen}
	<tr class="ui-table__more" data-transaction={id}>
		<td colspan="6" data-fold="all">
			<TransactionDetails
				{transaction}
				{names}
				{disabled}
				{track}
				{onsaved}
				bind:problem
				onclose={close}
			/>
		</td>
	</tr>
{/if}
