<script lang="ts">
	import { onDestroy, onMount } from 'svelte';
	import { reasonFor } from '$lib/api/client';
	import { formatDate, formatGain, formatMoney, formatRecentDate, isVisible } from '$lib/format';
	import { idSearch, searchAddress } from '$lib/navigation';
	import { Button, LoadProblem, Table } from '$lib/ui';
	import type { Account } from '../accounts/data';
	import { placeName } from '../budgets/data';
	import { describeAccounts, type Names } from '../transactions/data';
	import { AFTERWARDS, loadLater, type Later } from './data';

	interface Props {
		/** The day whose figure someone may remember. */
		day: string;
		main: string;
		accounts: Account[];
		/** It takes longer than the page, which doesn't wait for it. Null if there's nothing to say. */
		later: Later | null;
	}

	let { day, main, accounts, later = $bindable() }: Props = $props();

	let problem = $state<string | null>(null);
	let isOpen = $state(false);
	let isGone = false;
	let section: HTMLElement | undefined = $state();

	const SINCE = { added: 'Added', changed: 'Changed', deleted: 'Deleted' };

	const count = $derived(later?.transactions.length ?? 0);
	const others = $derived(later && isVisible(later.others, main) ? later.others : null);
	const names = $derived<Names>({
		accounts: new Map(accounts.map((account) => [account.id, placeName(account.id, accounts)])),
		categories: []
	});

	async function load() {
		problem = null;
		try {
			const found = await loadLater(day);
			if (!isGone) {
				later = found;
			}
		} catch (err) {
			problem = isGone ? null : reasonFor(err);
		}
	}

	onMount(() => {
		later = null;
		void load();
	});
	onDestroy(() => (isGone = true));
</script>

{#if problem !== null || later}
	<section class="ui-budget" aria-labelledby={AFTERWARDS} bind:this={section}>
		<h3 id={AFTERWARDS} class="ui-section__title" tabindex="-1">Changed afterwards</h3>
		{#if problem !== null}
			<LoadProblem
				reason={problem}
				onretry={load}
				findLoaded={() =>
					section?.querySelector('h3') ?? document.querySelector<HTMLElement>('[data-answer]')}
			/>
		{:else if later}
			<p>
				On {formatRecentDate(day)}, the books said
				<span class="ui-amount">{formatMoney(later.said, main)}</span>.
				{#if count > 0}
					Since then, {count}
					{count === 1 ? 'transaction' : 'transactions'} from before
					{count === 1 ? 'was' : 'were'} added, changed or deleted,
					<span class="ui-amount">{formatGain(later.effect, main)}</span>.
				{/if}
				{#if others !== null}
					{count > 0
						? 'Something else, such as a price or an archived account,'
						: 'Since then, something such as a price or an archived account'}
					changed it by <span class="ui-amount">{formatGain(others, main)}</span>.
				{/if}
				Now they say <span class="ui-amount">{formatMoney(later.says, main)}</span> for that day.
			</p>
			{#if count > 0}
				<div>
					<Button aria-expanded={isOpen} onclick={() => (isOpen = !isOpen)}>
						{isOpen ? 'Hide' : 'Show'}
						{count === 1 ? 'it' : 'them'}
					</Button>
				</div>
				{#if isOpen}
					<Table label="Changed afterwards" class="ui-table--reasons">
						<thead>
							<tr>
								<th scope="col" data-fold="main">Payee</th>
								<th scope="col" data-fold="hide">When and where</th>
								<th scope="col" class="ui-table__number" data-fold="figure">Change</th>
							</tr>
						</thead>
						<tbody>
							{#each later.transactions as transaction, index (transaction.id || index)}
								<tr>
									<th scope="row" data-fold="main">
										{#if transaction.id && transaction.since !== 'deleted'}
											<a href={searchAddress(idSearch(transaction.id))}
												>{transaction.payee || 'No payee'}</a
											>
										{:else}
											<span>{transaction.payee || 'No payee'}</span>
										{/if}
										<span class="ui-table__tag">{SINCE[transaction.since]}</span>
									</th>
									<td data-fold="detail">
										{formatDate(transaction.date)}, {describeAccounts(transaction, names)}
									</td>
									<td class="ui-table__number" data-fold="figure">
										{formatGain(transaction.counted ?? '0', main)}
									</td>
								</tr>
							{/each}
						</tbody>
					</Table>
				{/if}
			{/if}
		{/if}
	</section>
{/if}
