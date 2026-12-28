<script lang="ts">
	import type { Snippet } from 'svelte';
	import { on } from 'svelte/events';
	import type { Schemas } from '$lib/api/client';
	import type { Asset } from '$lib/books/book';
	import { formatList, formatMoney } from '$lib/format';
	import { figureAddress } from '$lib/navigation';
	import { Button, ProgressBar, Table } from '$lib/ui';
	import { assetName, type Account } from '../accounts/data';
	import { formTitle, partName, placeName, size, spendingOf, type Line, type Total } from './data';
	import MissingPrices from './MissingPrices.svelte';

	interface Props {
		included: boolean;
		lines: Schemas['SpendingLineOut'][];
		byId: Map<string, Line>;
		targetable: string[];
		main: string;
		assets: Asset[];
		accounts: Account[];
		openId: string | null;
		disabled: boolean;
		onopen: (line: Line) => void;
		form: Snippet;
	}

	let {
		included,
		lines,
		byId,
		targetable,
		main,
		assets,
		accounts,
		openId,
		disabled,
		onopen,
		form
	}: Props = $props();

	/** The arrow is also the keyboard action for all the parts of the row. */
	function openFromLine(group: HTMLTableSectionElement) {
		return on(group, 'click', ({ target }) => {
			if (
				target instanceof Element &&
				target.closest('[data-line]') &&
				!target.closest('a, button, form, select, input, label') &&
				!window.getSelection()?.toString()
			) {
				group.querySelector<HTMLButtonElement>('[data-details]')?.click();
			}
		});
	}
</script>

{#snippet amount({ value, missing }: Total)}
	{#if value === null}
		<span class="ui-table__warning">
			No price for {formatList(missing.map((asset) => assetName(asset, assets)))}
		</span>
	{:else}
		{formatMoney(value, main)}
		{#if missing.length > 0}
			<span class="ui-table__note"><MissingPrices {missing} {assets} /></span>
		{/if}
	{/if}
{/snippet}

<Table label={included ? 'In budget' : 'Outside budget'} class="ui-table--budget">
	<thead>
		<tr>
			<th scope="col" data-fold="main">Category</th>
			{#if included}
				<th scope="col" class="ui-table__number" data-fold="hide">Budgeted</th>
			{/if}
			<th scope="col" class="ui-table__number" data-fold="figure">Spent</th>
			{#if included}
				<th scope="col" class="ui-table__number" data-fold="hide">Remaining</th>
			{/if}
			<td data-fold="hide"></td>
		</tr>
	</thead>
	{#each lines as { id, budgeted, spent, remaining } (id)}
		{@const line = byId.get(id)}
		{@const name = placeName(id, accounts)}
		{#if line}
			{@const editable = included ? !line.target?.by_hand : targetable.includes(id)}
			<tbody
				data-editable={editable || undefined}
				data-open={openId === id || undefined}
				{@attach openFromLine}
			>
				<tr data-line={id} data-has-parts={line.parts.length > 0 || openId === id ? '' : undefined}>
					<th scope="row" data-fold="main">
						<a
							href={figureAddress(line.query, name)}
							data-short={name.length <= 10 ? 'true' : undefined}>{name}</a
						>
						{#if remaining && budgeted?.value && budgeted.value !== '0' && spent.value !== null}
							<ProgressBar
								label="Spent for {name} compared with budget"
								value={spent.value}
								max={budgeted.value}
							/>
						{/if}
						{#if !editable}
							<span class="ui-table__note">
								{#if included}
									Set in budget.journal
								{:else if line.target}
									An existing budget for money coming in prevents a spending budget here.
								{:else}
									Another budget overlaps this one.
								{/if}
							</span>
						{/if}
					</th>
					{#if included}
						<td class="ui-table__number" data-fold="detail">
							<span class="ui-budget__label">Budgeted</span>
							{#if budgeted}{@render amount(budgeted)}{/if}
							{#if line.target && line.target.amount.asset !== main}
								<span class="ui-table__note"
									>{formatMoney(size(line.target.amount.quantity), line.target.amount.asset)}</span
								>
							{/if}
							{#if line.target?.only_month}
								<span class="ui-table__note">Only this month</span>
							{/if}
						</td>
					{/if}
					<td class="ui-table__number" data-fold="figure">{@render amount(spent)}</td>
					{#if included}
						<td class="ui-table__number" data-fold="detail">
							<span class="ui-budget__label">Remaining</span>
							{#if remaining}{@render amount(remaining)}{:else}—{/if}
						</td>
					{/if}
					<td class="ui-table__action" data-fold="action">
						{#if editable}
							<Button
								aria-label={formTitle(id, included, accounts)}
								aria-expanded={openId === id}
								data-target={id}
								data-details
								{disabled}
								onclick={() => onopen(line)}
								><span>{included ? 'Edit budget' : 'Include in budget'}</span></Button
							>
						{/if}
					</td>
				</tr>
				{#each line.parts as part (part.id)}
					<tr class="ui-table__part" data-line={id}>
						<th scope="row" colspan={included ? 2 : 1} data-fold="main"
							>{partName(part.id, line, accounts)}</th
						>
						<td class="ui-table__number" data-fold="figure"
							>{@render amount(spendingOf(part.actual))}</td
						>
						<td colspan={included ? 2 : 1} data-fold="hide"></td>
					</tr>
				{/each}
				{#if openId === id}
					<tr class="ui-table__more">
						<td colspan={included ? 5 : 3} data-fold="all">{@render form()}</td>
					</tr>
				{/if}
			</tbody>
		{/if}
	{/each}
</Table>
