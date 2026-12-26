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

	/** With whom it was. If there may be others, it starts with how many transactions there are. */
	function describe({ count, payees }: Reason): string {
		const names = formatList(payees);
		if (payees.length > 0 && count <= payees.length) {
			return names;
		}
		const found = `${count} ${count === 1 ? 'transaction' : 'transactions'}`;
		return names ? `${found}, mostly ${names}` : found;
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
