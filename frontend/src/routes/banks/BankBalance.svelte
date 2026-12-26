<script lang="ts">
	import { formatChange, formatQuantity, formatRecentDate } from '$lib/format';
	import type { Account } from '../accounts/data';
	import type { BankAccount } from './data';

	/** What the bank last said that an account has. There may never have been anything to read. */
	let { at, account }: { at: BankAccount; account?: Account } = $props();

	/** What the books say it has, if that's something else. */
	const others = $derived.by(() => {
		const said = account?.bank_says;
		if (!said?.differs) {
			return null;
		}
		const { asset } = said.balance;
		const held = account?.holdings.find((holding) => holding.asset === asset);
		return formatChange(held?.quantity ?? '0', asset);
	});
</script>

{#if at.balance !== null && at.balance_date !== null}
	<span class="ui-rows__figure">
		{formatQuantity(at.balance.quantity, at.balance.asset)}
		{at.balance.asset}
		<span class="ui-rows__note">{formatRecentDate(at.balance_date)}</span>
		{#if others !== null}
			<span class="ui-rows__note">Your books have {others}</span>
		{/if}
	</span>
{/if}
