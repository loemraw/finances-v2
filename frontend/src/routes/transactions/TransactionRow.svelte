<script lang="ts">
	import { onDestroy, tick } from 'svelte';
	import { api, unwrap, type Schemas } from '$lib/api/client';
	import { formatDate } from '$lib/format';
	import { Button, Notice, Reason, SavingNote, SelectField, type SelectGroup } from '$lib/ui';
	import {
		categoryToChoose,
		countParts,
		describeAccounts,
		describeChange,
		describeOutcome,
		DIRECTIONS,
		nameOf,
		readFailure,
		titleOf,
		type Names,
		type Transaction
	} from './data';
	import NewCategoryForm from './NewCategoryForm.svelte';
	import TransactionDetails from './TransactionDetails.svelte';
	import { tellFailure } from './unsaved.svelte';

	interface Props {
		transaction: Transaction;
		names: Names;
		/** The choices for a category. */
		groups: SelectGroup[];
		/** Nothing can be saved, because the page shows the books from before a save. */
		disabled: boolean;
		/** How many rows are saving, this one included. */
		rowsSaving: number;
		/** Load the page again. The text says what was saved, in case that fails. */
		onsaved: (saved: string, isNewCategory?: boolean) => Promise<void>;
		ondeleted: (saved: string) => Promise<void>;
	}

	let {
		transaction,
		names,
		groups,
		disabled,
		rowsSaving = $bindable(),
		onsaved,
		ondeleted
	}: Props = $props();

	const NEW = 'new';

	const id = $derived(transaction.id);
	const title = $derived(titleOf(transaction));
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
	let error = $state<string | null>(null);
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
		error = null;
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
					await onsaved(describeOutcome(failure), body.new_category != null);
				}
				const attempt = { title, done: describeAttempt() };
				tellFailure(isGone, attempt, failure, (reason) => (error = reason));
				return null;
			}
			await onsaved(saved, body.new_category != null);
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
				`${title} is in ${nameOf(wanted, names)} now.`,
				// What was chosen last, which may be after this save started.
				() => `changed to ${nameOf(chosen ?? value, names)}`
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
			`${title} is in ${nameOf(name, names)} now.`,
			() => `changed to ${nameOf(name, names)}`
		);
		if (text !== null) {
			await stopNaming();
		}
	}

	async function stopNaming() {
		isNaming = false;
		error = null;
		await focusOn('select');
	}

	async function markReviewed() {
		if (!saving) {
			const saved = `${title} is marked as reviewed.`;
			const attempt = () => 'marked as reviewed';
			await change({ review: 'reviewed' }, transaction.text, saved, attempt);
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
		<span id="{uid}-payee">{transaction.payee || 'No payee'}</span>
		{#if transaction.review === 'to_review'}
			<span class="ui-table__tag ui-table__warning">To review</span>
		{/if}
		{#if transaction.upcoming}
			<span class="ui-table__tag">Upcoming</span>
		{/if}
		{#if transaction.note}
			<span class="ui-table__comment">{transaction.note}</span>
		{/if}
		<SavingNote {saving} />
	</td>
	<td class="ui-table__category" data-fold="category">
		{#if category !== null && id}
			<SelectField
				label="Category for {title}"
				labelHidden
				{options}
				{disabled}
				bind:value={() => (isNaming ? NEW : (chosen ?? category)), (value) => void choose(value)}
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
	</td>
	<td
		class="ui-table__action"
		data-fold="action"
		data-wide={transaction.review === 'to_review' ? 'true' : undefined}
	>
		{#if id}
			<div class="ui-table__buttons">
				{#if transaction.review === 'to_review'}
					<Button aria-describedby="{uid}-payee" {disabled} onclick={markReviewed}
						>Mark as reviewed</Button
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
			<Notice tone="error"><Reason reason={error} /></Notice>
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
				{ondeleted}
				onclose={close}
			/>
		</td>
	</tr>
{/if}
