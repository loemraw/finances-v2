<script lang="ts">
	import { onDestroy, tick, untrack } from 'svelte';
	import { api, reasonFor, unwrap } from '$lib/api/client';
	import {
		Button,
		KeyValueList,
		LoadProblem,
		Notice,
		Reason,
		SavingNote,
		TextField
	} from '$lib/ui';
	import {
		describeOutcome,
		describeParts,
		loadEntry,
		readFailure,
		titleOf,
		type Entry,
		type Names,
		type Transaction
	} from './data';
	import { tellFailure } from './unsaved.svelte';

	interface Props {
		transaction: Transaction;
		names: Names;
		disabled: boolean;
		/** Runs a save, and counts it. */
		track: <T>(save: () => Promise<T>) => Promise<T>;
		onsaved: (saved: string) => Promise<void>;
		ondeleted: (saved: string) => Promise<void>;
		onclose: () => Promise<void>;
	}

	let { transaction, names, disabled, track, onsaved, ondeleted, onclose }: Props = $props();

	/** What's in the books. A save only replaces this. */
	let entry = $state.raw<Entry | null>(null);
	let text = $state('');
	let loadError = $state<string | null>(null);
	/** Why the last save failed. */
	let problem = $state<string | null>(null);
	/** It has changed since it was opened, so what's in the books is shown next to what's typed. */
	let isBehind = $state(false);
	let isConfirming = $state(false);
	let busy = $state<'saving' | 'deleting' | 'parting' | null>(null);
	let section: HTMLElement | undefined = $state();
	let isGone = false;

	const title = $derived(titleOf(transaction));
	const facts = $derived([
		...describeParts(transaction, names),
		...(transaction.note ? [{ term: 'Note', value: transaction.note }] : []),
		...(entry
			? [{ term: 'Where it came from', value: `${entry.file}, line ${entry.line}`, mono: true }]
			: [])
	]);
	const lines = $derived(Math.min(Math.max(text.split('\n').length + 1, 4), 16));

	async function load() {
		try {
			const next = await loadEntry(transaction.id);
			// What has been typed stays, and so does what it was typed over.
			if (entry === null || text === entry.text) {
				entry = next;
				text = next.text;
			}
			loadError = null;
		} catch (err) {
			loadError = entry === null ? readFailure(err).reason : null;
		}
	}

	/** Save or delete, going by the text that was shown. */
	async function run(
		doing: 'saving' | 'deleting',
		done: string,
		request: (expected: string) => Promise<void>
	) {
		if (busy || entry === null) {
			return;
		}
		busy = doing;
		problem = null;
		const { text: expected } = entry;
		await track(async () => {
			try {
				await request(expected);
			} catch (err) {
				await explain(err, done);
			}
		});
		busy = null;
	}

	async function explain(err: unknown, done: string) {
		const failure = readFailure(err);
		tellFailure(isGone, { title, done }, failure, (reason) => (problem = reason));
		if (failure.isStale) {
			try {
				entry = await loadEntry(transaction.id);
				isBehind = true;
			} catch (again) {
				problem = readFailure(again).reason;
			}
		}
		if (failure.isStale || failure.isUnclear) {
			// The row may be outdated too. Saving again doesn't have to wait for that.
			void onsaved(describeOutcome(failure));
		}
	}

	async function save(event: SubmitEvent) {
		event.preventDefault();
		const typed = text;
		await run('saving', 'saved', async (expected) => {
			await unwrap(
				api.PUT('/api/entries/{entry_id}', {
					params: { path: { entry_id: transaction.id } },
					body: { expected, text: typed }
				})
			);
			await onsaved(`${title} is saved.`);
			if (!isGone) {
				await onclose();
			}
		});
	}

	async function remove() {
		await run('deleting', 'deleted', async (expected) => {
			await unwrap(
				api.DELETE('/api/entries/{entry_id}', {
					params: { path: { entry_id: transaction.id } },
					body: { expected }
				})
			);
			await ondeleted(`Deleted ${title}.`);
		});
	}

	/** What a sync took for a move goes back to what the banks sent. */
	async function takeApart() {
		if (busy) {
			return;
		}
		busy = 'parting';
		problem = null;
		await track(async () => {
			try {
				await unwrap(
					api.POST('/api/transactions/{entry_id}/apart', {
						params: { path: { entry_id: transaction.id } }
					})
				);
			} catch (err) {
				const failure = { ...readFailure(err), reason: reasonFor(err) };
				const attempt = { title, done: 'taken apart' };
				tellFailure(isGone, attempt, failure, (reason) => (problem = reason));
				if (failure.isUnclear) {
					void onsaved(describeOutcome(failure));
				}
				return;
			}
			await onsaved(`${title} is two transactions now.`);
			if (!isGone) {
				await onclose();
			}
		});
		busy = null;
	}

	async function ask(isAsking: boolean) {
		isConfirming = isAsking;
		await tick();
		section?.querySelector<HTMLElement>(isAsking ? '[data-confirm]' : '[data-delete]')?.focus();
	}

	onDestroy(() => {
		isGone = true;
	});

	// Each time the page loads again, because the text may be another one then.
	$effect(() => {
		void transaction;
		untrack(() => void load());
	});
</script>

<section class="ui-stack" aria-label="Details of {title}" bind:this={section}>
	<KeyValueList items={facts} />

	{#if loadError !== null}
		<LoadProblem reason={loadError} onretry={load} />
	{:else if entry !== null}
		{#if entry.recognized_move}
			<div class="ui-form__actions">
				<Button disabled={disabled || busy !== null || text !== entry.text} onclick={takeApart}
					>These are two transactions</Button
				>
				<SavingNote saving={busy === 'parting'} />
			</div>
		{/if}
		<form class="ui-stack" novalidate onsubmit={save}>
			<div class={isBehind ? 'ui-compare' : undefined}>
				<TextField label="hledger text" mono multiline rows={lines} bind:value={text} />
				{#if isBehind}
					<div class="ui-field">
						<p class="ui-field__label">In the books now</p>
						<pre class="ui-code ui-compare__now">{entry.text}</pre>
					</div>
				{/if}
			</div>
			{#if problem}
				<Notice tone="error">
					<Reason reason={problem} />
					{#if isBehind}<p>Saving again keeps what you typed.</p>{/if}
				</Notice>
			{/if}
			{#if isConfirming}
				<div
					class="ui-stack ui-stack--sm"
					role="group"
					aria-labelledby="confirm-{transaction.id}"
					tabindex="-1"
					data-confirm
				>
					<p id="confirm-{transaction.id}">
						Delete {title}? You can undo it on the History page.
					</p>
					<div class="ui-form__actions">
						<Button disabled={disabled || (busy !== null && busy !== 'deleting')} onclick={remove}
							>Delete</Button
						>
						<Button disabled={busy !== null} onclick={() => ask(false)}>Keep it</Button>
						<SavingNote saving={busy === 'deleting'} />
					</div>
				</div>
			{:else}
				<div class="ui-form__actions">
					<Button type="submit" variant="primary" {disabled}>Save</Button>
					<Button disabled={busy !== null} onclick={onclose}>Cancel</Button>
					<SavingNote saving={busy === 'saving'} />
					<Button
						class="ui-form__last"
						data-delete
						disabled={disabled || busy !== null}
						onclick={() => ask(true)}>Delete transaction</Button
					>
				</div>
			{/if}
		</form>
	{/if}
</section>
