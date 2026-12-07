<script lang="ts">
	import { categoryStyle } from '#lib/categories.ts';
	import Icon from './Icon.svelte';

	/** A round tile with the category's icon on its tinted colour. */
	let { category, size = 40 }: { category: string; size?: number } = $props();
	let style = $derived(categoryStyle(category));
</script>

<span class="tile" style:--c={style.color} style:--s="{size}px" aria-hidden="true">
	<Icon name={style.icon} size={Math.round(size * 0.5)} strokeWidth={1.9} />
</span>

<style>
	.tile {
		flex: none;
		display: grid;
		place-items: center;
		width: var(--s);
		height: var(--s);
		border-radius: 50%;
		color: var(--c);
		background: color-mix(in srgb, var(--c) 14%, transparent);
	}
</style>
