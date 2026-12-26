<script lang="ts">
	import { formatQuantity, formatRecentDate } from '$lib/format';
	import type { BankAccount } from './data';

	/** What the bank last said that an account has. There may never have been anything to read. */
	let { at }: { at: BankAccount } = $props();
</script>

{#if at.balance !== null && at.balance_date !== null}
	<span class="ui-rows__figure">
		{formatQuantity(at.balance.quantity, at.balance.asset)}
		{at.balance.asset}
		<span class="ui-rows__note">{formatRecentDate(at.balance_date)}</span>
	</span>
{/if}
