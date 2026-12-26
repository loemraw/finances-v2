<script lang="ts">
	import { onMount, tick, untrack } from 'svelte';
	import { formatMoney, formatMonth } from '$lib/format';
	import { Button, Notice } from '$lib/ui';
	import { refreshAfter, show } from '../transactions/shown';
	import {
		loadBudgetPage,
		searchAddress,
		size,
		thisMonth,
		type BudgetData,
		type Line,
		type Total
	} from './data';
	import LinesTable from './LinesTable.svelte';
	import MissingPrices from './MissingPrices.svelte';
	import MonthFigure from './MonthFigure.svelte';
	import TargetForm from './TargetForm.svelte';

	/** What the page shows first. It refreshes itself after a save. */
	let { initial }: { initial: BudgetData } = $props();

	const ADDING = 'add';

	let loaded = $state.raw<BudgetData>(untrack(() => initial));
	/** The line whose target is open, or ADDING. No line has such an id. */
	let openForm = $state<string | null>(null);
	/** While something is being saved, nothing else on the page can start. */
	let busy = $state(false);
	/** What was saved. */
	let done = $state<string | null>(null);
	/** What was saved before a load failed, so the page still shows the figures from before it. */
	let stale = $state<string | null>(null);
	let body: HTMLElement | undefined = $state();
	let started = 0;

	const id = $props.id();
	const isStale = $derived(stale !== null);
	const budget = $derived(loaded.budget);
	const withTarget = $derived(budget.lines.filter((line) => line.target !== null));
	const others = $derived(budget.lines.filter((line) => line.target === null));
	const targetable = $derived(
		budget.targetable.filter((place) => !withTarget.some((line) => line.id === place))
	);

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

	function open(what: string) {
		if (openForm === what) {
			void focusOn('form :is(select, input)');
			return;
		}
		if (!isStale) {
			done = null;
		}
		openForm = what;
	}

	/** Close the form and return to the button that opened it. */
	async function close() {
		const opener = openForm;
		openForm = null;
		await focusOn(
			opener === ADDING ? '[data-add-target]' : `[data-target="${CSS.escape(opener ?? '')}"]`
		);
	}

	/** Get the month again after a save, here or elsewhere. If that fails, what's shown stays. */
	async function refresh(saved: string) {
		const refreshing = ++started;
		const next = await loadBudgetPage(budget.month);
		if (refreshing !== started) {
			return; // a later one has all that this one has
		}
		if (next.state === 'ready') {
			loaded = next;
			stale = null;
		} else {
			stale = saved.replace(/\.$/, '');
		}
	}

	async function finish(place: string, message: string) {
		await refreshAfter(`Saved. ${message}.`);
		done = message;
		busy = false;
		openForm = null;
		await focusOn(`[data-target="${CSS.escape(place)}"]`, '[data-result]');
	}

	async function refreshAgain() {
		busy = true;
		await refresh(stale ?? '');
		busy = false;
		await focusOn('[data-result]');
	}

	onMount(() => show(refresh, initial.askedAt));
</script>

{#snippet form(line: Line | null)}
	<TargetForm
		{line}
		month={budget.month}
		main={loaded.main}
		accounts={loaded.accounts}
		{targetable}
		bind:busy
		onsaved={finish}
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
		openId={openForm}
		disabled={busy || isStale}
		onopen={open}
		{form}
	/>
{/snippet}

<div bind:this={body}>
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
					{formatMoney(size(value), loaded.main)} that nothing explains.
				{/if}
				<MissingPrices {missing} assets={loaded.assets} />
				<a href={searchAddress(budget.unexplained_query)}>See what changed</a>
			</p>
		</div>
	{/if}

	{#if budget.not_shown}
		{@const { value, missing } = budget.not_shown}
		<div class="ui-section">
			<p>
				{value === null ? "There's more that" : `${formatMoney(value, loaded.main)} more`}
				isn't in these figures. It's in transactions whose parts have different dates or don't balance.
				<MissingPrices {missing} assets={loaded.assets} />
			</p>
		</div>
	{/if}

	{#if done !== null || stale !== null}
		<div class="ui-section" tabindex="-1" data-result>
			<Notice tone="status">
				{#if stale !== null}
					<div class="ui-stack ui-stack--sm">
						<p>
							{stale}, but the page couldn't refresh. The figures shown may be from before.
						</p>
						<div><Button disabled={busy} onclick={refreshAgain}>Try again</Button></div>
					</div>
				{:else}
					{done}.
				{/if}
			</Notice>
		</div>
	{/if}

	<section class="ui-budget" aria-labelledby="{id}-targets">
		<div class="ui-section__header">
			<h3 id="{id}-targets" class="ui-section__title">Targets</h3>
			{#if budget.targetable.length > 0}
				<div>
					<Button
						data-add-target
						disabled={busy || isStale}
						aria-expanded={openForm === ADDING ? 'true' : undefined}
						onclick={() => open(ADDING)}
					>
						Add a target
					</Button>
				</div>
			{/if}
		</div>
		{#if openForm === ADDING}
			<div class="ui-panel">{@render form(null)}</div>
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
</div>
