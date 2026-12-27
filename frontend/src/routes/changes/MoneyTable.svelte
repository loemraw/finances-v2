<script lang="ts">
	import { formatGain, formatList } from '$lib/format';
	import { figureAddress } from '$lib/navigation';
	import { Table } from '$lib/ui';
	import type { Account } from '../accounts/data';
	import { reasonName, type Reason } from './data';

	interface Props {
		reasons: Reason[];
		main: string;
		accounts: Account[];
	}

	let { reasons, main, accounts }: Props = $props();

	/** The backend names no more than these, so there may be others. */
	const MOST_PAYEES = 3;

	/** With whom it was, or what it means if it wasn't with anyone. */
	function describe({ kind, count, payees }: Reason): string {
		if (kind === 'added') {
			return 'What accounts already held when they were added';
		}
		if (kind === 'unexplained') {
			return 'Balances were updated without a transaction that says why';
		}
		const names = formatList(payees);
		if (payees.length > 0 && count <= payees.length) {
			return names;
		}
		const found = `${count} ${count === 1 ? 'transaction' : 'transactions'}`;
		if (!names) {
			return found;
		}
		return `${found}${payees.length < MOST_PAYEES ? ' with' : ', mostly'} ${names}`;
	}
</script>

<Table label="Money" class="ui-table--reasons">
	<thead>
		<tr>
			<th scope="col" data-fold="main">Where from or to</th>
			<th scope="col" data-fold="hide">With whom</th>
			<th scope="col" class="ui-table__number" data-fold="figure">Change</th>
		</tr>
	</thead>
	<tbody>
		{#each reasons as reason (reason.account)}
			{@const name = reasonName(reason, accounts)}
			<tr>
				<th scope="row" data-fold="main">
					<a
						href={figureAddress(reason.query, name)}
						data-short={name.length <= 10 ? 'true' : undefined}>{name}</a
					>
				</th>
				<td data-fold="detail">{describe(reason)}</td>
				<td class="ui-table__number" data-fold="figure">{formatGain(reason.effect, main)}</td>
			</tr>
		{/each}
	</tbody>
</Table>
