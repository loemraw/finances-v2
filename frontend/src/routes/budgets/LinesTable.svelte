<script lang="ts">
	import type { Snippet } from 'svelte';
	import type { Asset } from '$lib/books/book';
	import { formatList, formatMoney } from '$lib/format';
	import { figureAddress } from '$lib/navigation';
	import { Button, ProgressBar, Table } from '$lib/ui';
	import { assetName, type Account } from '../accounts/data';
	import { isIdle, partName, placeName, size, type Line, type Target, type Total } from './data';
	import MissingPrices from './MissingPrices.svelte';

	interface Props {
		label: string;
		/** All with a target, or all without one. */
		lines: Line[];
		/** Whether the month has ended. */
		isOver: boolean;
		main: string;
		assets: Asset[];
		accounts: Account[];
		/** The line whose form is open. */
		openId: string | null;
		disabled: boolean;
		onopen: (line: Line) => void;
		onremove: (line: Line) => void;
		form: Snippet;
	}

	let {
		label,
		lines,
		isOver,
		main,
		assets,
		accounts,
		openId,
		disabled,
		onopen,
		onremove,
		form
	}: Props = $props();

	const hasTargets = $derived(lines.some((line) => line.target !== null));

	/** What the amount that's left is. */
	function wordFor({ direction }: Line, left: string): string {
		const isBelow = left.startsWith('-');
		if (direction === 'out') {
			return isBelow || left === '0' ? 'left' : 'over';
		}
		return isBelow ? 'extra' : 'to come';
	}

	/** How far along a line is. Money that went the other way doesn't count. */
	function progressOf({ direction, actual }: Line): string {
		const value = actual.value ?? '0';
		return (direction === 'out') === value.startsWith('-') ? size(value) : '0';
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

{#snippet targetAmount({ amount: set, value, only_month }: Target)}
	{formatMoney(set.quantity, set.asset)}
	{#if set.asset !== main}
		<span class="ui-table__note">
			{#if value.value === null}
				No price
			{:else}
				Worth <span class="ui-amount">{formatMoney(value.value, main)}</span>
			{/if}
		</span>
	{/if}
	{#if only_month}
		<span class="ui-table__note">Only this month</span>
	{/if}
{/snippet}

<Table {label} class={hasTargets ? 'ui-table--targets' : 'ui-table--lines'}>
	<thead>
		<tr>
			<th scope="col" data-fold="main">What for</th>
			<th scope="col" class="ui-table__number" data-fold="figure">{isOver ? 'Total' : 'So far'}</th>
			{#if hasTargets}
				<th scope="col" class="ui-table__number" data-fold="hide">Target</th>
				<th scope="col" data-fold="hide">What's left</th>
			{/if}
			<td data-fold="hide"></td>
		</tr>
	</thead>
	<tbody>
		{#each lines as line (line.id)}
			{@const name = placeName(line.id, accounts)}
			{@const idle = isIdle(line, accounts)}
			<tr
				data-line={line.id}
				data-has-parts={line.parts.length > 0 || openId === line.id ? '' : undefined}
			>
				<th scope="row" data-fold="main"
					>{#if idle}{name}{:else}<a
							href={figureAddress(line.query, name)}
							data-short={name.length <= 10 ? 'true' : undefined}>{name}</a
						>{/if}</th
				>
				<td class="ui-table__number" data-fold="figure">
					{#if !idle}{@render amount(line.actual)}{/if}
				</td>
				{#if line.target}
					{@const { left, value } = line.target}
					<td class="ui-table__number ui-table__target" data-fold="detail">
						{#if !idle}{@render targetAmount(line.target)}{/if}
					</td>
					<td class="ui-table__left" data-fold="detail">
						{#if idle}
							This is an everyday account now, so nothing counts toward it.
						{:else if left.value !== null && value.value !== null}
							<span class="ui-amount">{formatMoney(size(left.value), main)}</span>
							{wordFor(line, left.value)}
							<ProgressBar
								label="{name}, compared with its target"
								value={progressOf(line)}
								max={size(value.value)}
							/>
						{/if}
					</td>
				{/if}
				<td class="ui-table__action" data-fold="action">
					{#if line.target?.by_hand}
						<span class="ui-table__note">Set in budget.journal</span>
					{:else if idle}
						<Button
							aria-label="Remove target for {name}"
							data-target={line.id}
							{disabled}
							onclick={() => onremove(line)}>Remove target</Button
						>
					{:else}
						<Button
							aria-label="{line.target ? 'Change target' : 'Set a target'} for {name}"
							aria-expanded={openId === line.id ? 'true' : undefined}
							data-target={line.id}
							{disabled}
							onclick={() => onopen(line)}
						>
							{line.target ? 'Change' : 'Set a target'}
						</Button>
					{/if}
				</td>
			</tr>
			{#each line.parts as part (part.id)}
				<tr class="ui-table__part">
					<th scope="row" data-fold="main">{partName(part.id, line, accounts)}</th>
					<td class="ui-table__number" data-fold="figure">{@render amount(part.actual)}</td>
					<td colspan={hasTargets ? 3 : 1} data-fold="hide"></td>
				</tr>
			{/each}
			{#if openId === line.id}
				<tr data-line={line.id}>
					<td colspan={hasTargets ? 5 : 3} data-fold="all">{@render form()}</td>
				</tr>
			{/if}
		{/each}
	</tbody>
</Table>
