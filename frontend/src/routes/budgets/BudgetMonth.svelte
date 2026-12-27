<script lang="ts">
	import { onDestroy, onMount, tick, untrack } from 'svelte';
	import { formatMoney, formatMonth, formatMonthName } from '$lib/format';
	import { figureAddress } from '$lib/navigation';
	import { Button, focusLost, Notice, SavingNote, showErrors } from '$lib/ui';
	import SaveFailure from '../transactions/SaveFailure.svelte';
	import SaveOutcome from '../transactions/SaveOutcome.svelte';
	import { show, type Outcome } from '../transactions/shown';
	import {
		addUp,
		isIdle,
		loadBudgetPage,
		placeName,
		size,
		thisMonth,
		type BudgetData,
		type Line,
		type Total
	} from './data';
	import LinesTable from './LinesTable.svelte';
	import MissingPrices from './MissingPrices.svelte';
	import MonthFigure from './MonthFigure.svelte';
	import { TargetDraft } from './target-draft.svelte';
	import TargetForm from './TargetForm.svelte';

	/** What the page shows first. It refreshes itself after a save. */
	let { initial }: { initial: BudgetData } = $props();

	/** Where someone is on the page. */
	interface Place {
		element: HTMLElement;
		line: string | null;
		/** Which table the line is in, and where. */
		isTarget: boolean;
		index: number;
		/** Which one of the form's controls has the focus, and where in its text. */
		control: number;
		caret: number | null;
	}

	let loaded = $state.raw<BudgetData>(untrack(() => initial));
	/** The target that someone is setting. */
	let draft = $state.raw<TargetDraft | null>(null);
	/** What failed to load is loading again. */
	let retrying = $state(false);
	/** What was saved last. */
	let done = $state.raw<Outcome | null>(null);
	/** What was saved before a load failed, so the page still shows the figures from before it. */
	let stale = $state.raw<Outcome | null>(null);
	let body: HTMLElement | undefined = $state();
	let result: HTMLElement | undefined = $state();
	let lastFocused: HTMLElement | null = null;
	let started = 0;
	let shown = 0;

	const id = $props.id();
	const isStale = $derived(stale !== null);
	/** While something is being saved, nothing else on the page can start. */
	const busy = $derived(retrying || (draft !== null && draft.running !== null));
	const budget = $derived(loaded.budget);
	const withTarget = $derived(budget.lines.filter((line) => line.target !== null));
	const others = $derived(budget.lines.filter((line) => line.target === null));
	/** What the open form is about, unless that's chosen there or the month doesn't list it any more. */
	const openLine = $derived(budget.lines.find((line) => line.id === draft?.line) ?? null);
	/**
	 * What can get a target: nothing that has one, or that's in or around something that does. What
	 * someone has chosen stays, whatever is saved meanwhile.
	 */
	const targetable = $derived.by(() => {
		const chosen = draft?.place;
		const places = budget.targetable.filter(
			(place) =>
				place === chosen ||
				!withTarget.some((line) => !isIdle(line, loaded.accounts) && addUp(line.id, place))
		);
		return chosen && !places.includes(chosen) ? [...places, chosen] : places;
	});

	function hasAny({ value, missing }: Total): boolean {
		return value !== '0' || missing.length > 0;
	}

	async function focusOn(...selectors: string[]) {
		await tick();
		selectors
			.map((selector) => body?.querySelector<HTMLElement>(selector))
			.find((element) => element && !element.matches(':disabled'))
			?.focus();
	}

	/** Set the target of a line, or of whatever is chosen in the form. */
	async function open(line: Line | null) {
		if (draft?.line !== (line?.id ?? null)) {
			if (!isStale) {
				done = null;
			}
			draft = new TargetDraft(line);
		}
		await focusOn('form :is(select, input)');
	}

	/** Remove a target toward which nothing counts any more. */
	async function remove(line: Line) {
		done = null;
		draft = draft?.line === line.id ? draft : new TargetDraft(line);
		const monthName = formatMonthName(budget.month);
		await draft.send(budget.month, null, {
			name: placeName(line.id, loaded.accounts),
			amount: '',
			months: line.target?.only_month ? `only in ${monthName}` : `from ${monthName} on`
		});
		// A button that can't be pressed loses the focus.
		const find = () => body?.querySelector<HTMLElement>(`[data-target="${CSS.escape(line.id)}"]`);
		await focusLost(find);
		if (draft?.failed) {
			showErrors(find()?.closest('tbody'));
		}
	}

	/** Close the form and return to the button that opened it. */
	async function close() {
		const opener = draft?.line ?? null;
		draft = null;
		await focusOn(
			...(opener === null ? [] : [`[data-target="${CSS.escape(opener)}"]`]),
			'[data-add-target]'
		);
	}

	/**
	 * Load the month again after a save, here or elsewhere, and say what was saved. If that fails,
	 * what's shown stays.
	 */
	async function refresh(outcome: Outcome) {
		const refreshing = ++started;
		// What was saved before this load is in it.
		const finished = draft?.isSaved ? draft : null;
		const next = await loadBudgetPage(budget.month);
		const from = findPlace();
		if (finished && draft === finished) {
			draft = null;
		}
		const isNewer = refreshing > shown;
		if (next.state === 'ready') {
			// Each load has every change from before it started, so an older one adds nothing.
			if (isNewer) {
				shown = refreshing;
				loaded = next;
				stale = null;
			}
			done = outcome.isSaved ? outcome : null;
		} else if (isNewer) {
			stale = outcome;
		}
		await tick();
		if (from && !from.element.isConnected && document.activeElement === document.body) {
			returnTo(from);
		} else if (isStale && from?.element.matches(':disabled')) {
			// It can't be pressed until the page has loaded.
			result?.querySelector('button')?.focus();
		}
	}

	/** What has the focus, or had it until a save made that something that can't be pressed. */
	function findPlace(): Place | null {
		const { activeElement } = document;
		const isWaiting = activeElement === document.body && lastFocused?.matches(':disabled');
		const element = isWaiting ? lastFocused : activeElement;
		if (!(element instanceof HTMLElement) || !body?.contains(element)) {
			return null;
		}
		const line = element.closest<HTMLElement>('[data-line]')?.dataset.line ?? null;
		const isTarget = withTarget.some(({ id }) => id === line);
		return {
			element,
			line,
			isTarget,
			index: (isTarget ? withTarget : others).findIndex(({ id }) => id === line),
			control: listControls().indexOf(element),
			caret: element instanceof HTMLInputElement ? element.selectionStart : null
		};
	}

	/** What the open form is filled in with, and then its buttons. */
	function listControls(): HTMLElement[] {
		return ['select, input', 'button'].flatMap((selector) => [
			...(body?.querySelector('form')?.querySelectorAll<HTMLElement>(selector) ?? [])
		]);
	}

	/** Keep the focus where it was. If the line has moved, that's on the one now in its place. */
	function returnTo({ line, isTarget, index, control, caret }: Place) {
		const again = control >= 0 ? listControls()[control] : undefined;
		if (again) {
			again.focus();
			if (caret !== null && again instanceof HTMLInputElement) {
				again.setSelectionRange(caret, caret);
			}
			return;
		}
		const lines = isTarget ? withTarget : others;
		const next = lines.find(({ id }) => id === line) ?? lines[Math.min(index, lines.length - 1)];
		const selectors =
			next && index >= 0
				? ['button', 'a'].map((what) => `[data-line="${CSS.escape(next.id)}"] ${what}`)
				: ['[data-add-target]'];
		const found = selectors
			.map((selector) => body?.querySelector<HTMLElement>(selector))
			.find((element) => element && !element.matches(':disabled'));
		if (found) {
			found.focus();
		} else {
			focusResult();
		}
	}

	/** What the page says about a save, or the month if it says nothing. Nothing scrolls. */
	function focusResult() {
		const target = stale || done ? result : document.querySelector<HTMLElement>('[data-month]');
		target?.focus({ preventScroll: true });
	}

	async function refreshAgain() {
		retrying = true;
		await refresh(stale ?? { text: '', isSaved: false });
		retrying = false;
		await tick();
		focusResult();
	}

	onMount(() => show(refresh, initial.askedAt));

	onDestroy(() => {
		if (draft) {
			draft.isLeft = true;
		}
	});
</script>

{#snippet targetForm(draft: TargetDraft)}
	<TargetForm
		{draft}
		target={openLine?.target ?? null}
		month={budget.month}
		main={loaded.main}
		accounts={loaded.accounts}
		{targetable}
		{busy}
		oncancel={close}
	/>
{/snippet}

{#snippet table(label: string, lines: Line[])}
	<LinesTable
		{label}
		{lines}
		isOver={budget.month < thisMonth()}
		main={loaded.main}
		assets={loaded.assets}
		accounts={loaded.accounts}
		openId={draft?.line ?? null}
		disabled={busy || isStale}
		onopen={open}
		onremove={remove}
	>
		{#snippet form()}
			{#if draft && openLine && isIdle(openLine, loaded.accounts)}
				<!-- There's nothing to fill in. -->
				{#if draft.failed}
					<Notice tone="error"><SaveFailure {...draft.failed} /></Notice>
				{/if}
				<SavingNote saving={draft.running !== null} />
			{:else if draft}
				{@render targetForm(draft)}
			{/if}
		{/snippet}
	</LinesTable>
{/snippet}

<div
	onfocusin={({ target }) => (lastFocused = target instanceof HTMLElement ? target : null)}
	bind:this={body}
>
	<div class="ui-figures">
		<MonthFigure label="Money in" total={budget.in} main={loaded.main} assets={loaded.assets} />
		<MonthFigure label="Money out" total={budget.out} main={loaded.main} assets={loaded.assets} />
		<MonthFigure label="Left over" total={budget.left} main={loaded.main} assets={loaded.assets} />
	</div>

	{#if hasAny(budget.unexplained)}
		{@const { value, missing } = budget.unexplained}
		<div class="ui-section">
			<p>
				{#if value === null}
					Your everyday accounts also changed in a way that nothing explains.
				{:else}
					Your everyday accounts also {value.startsWith('-') ? 'lost' : 'gained'}
					<span class="ui-amount">{formatMoney(size(value), loaded.main)}</span> that nothing explains.
				{/if}
				<MissingPrices {missing} assets={loaded.assets} />
				<a href={figureAddress(budget.unexplained_query, 'Unexplained changes')}>See what changed</a
				>
			</p>
		</div>
	{/if}

	{#if budget.not_shown}
		{@const { value, missing } = budget.not_shown}
		<div class="ui-section">
			<p>
				{#if value === null || value === '0'}
					There's more that
				{:else}
					<span class="ui-amount">{formatMoney(size(value), loaded.main)}</span> that {value.startsWith(
						'-'
					)
						? 'went out'
						: 'came in'}
				{/if}
				isn't in these figures. It's in transactions written by hand, whose parts have different dates
				or don't balance.
				<MissingPrices {missing} assets={loaded.assets} />
			</p>
		</div>
	{/if}

	<section class="ui-budget" aria-labelledby="{id}-targets">
		<div class="ui-section__header">
			<h3 id="{id}-targets" class="ui-section__title">Targets</h3>
			{#if targetable.length > 0}
				<div>
					<Button
						data-add-target
						disabled={busy || isStale}
						aria-expanded={draft?.line === null ? 'true' : undefined}
						onclick={() => open(null)}
					>
						Add a target
					</Button>
				</div>
			{/if}
		</div>
		{#if draft && !openLine}
			<div class="ui-panel">{@render targetForm(draft)}</div>
		{/if}
		{#if withTarget.length > 0}
			{@render table('Targets', withTarget)}
		{:else}
			<p>
				No targets in {formatMonth(budget.month)}.
				{budget.targetable.length > 0
					? 'Set one for anything you want to keep an eye on.'
					: 'You can set them once there are categories.'}
			</p>
		{/if}
	</section>

	<section class="ui-budget" aria-labelledby="{id}-others">
		<h3 id="{id}-others" class="ui-section__title">Everything else</h3>
		{#if others.length > 0}
			{@render table('Everything else', others)}
		{:else}
			<p>No {withTarget.length > 0 ? 'other ' : ''}money went in or out.</p>
		{/if}
	</section>

	<SaveOutcome {stale} {done} disabled={busy} onretry={refreshAgain} bind:element={result} />
</div>
