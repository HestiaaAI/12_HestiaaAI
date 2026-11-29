"""Store departments, not store-specific aisle numbers; uncertain items stay in Other."""
import re

DEPARTMENTS = (
    ('produce', '🥬', 'Produce', 'banana tomato apple broccoli spinach avocado onion potato carrot lettuce ginger vegetable fruit sabji'),
    ('frozen', '🧊', 'Frozen', 'frozen icecream'),
    ('dairy', '🥛', 'Dairy & eggs', 'milk yogurt yoghurt cheese paneer egg butter cream'),
    ('pantry', '🍚', 'Rice, grains & pantry', 'rice dal lentil oat cereal oil flour pasta roti chana bread salt sugar spice'),
    ('drinks', '☕', 'Drinks', 'coffee tea water juice soda drink'),
    ('care', '🧴', 'Personal care', 'shampoo vaseline pad tampon skincare toothpaste soap lotion deodorant'),
    ('cleaning', '🧽', 'Cleaning & household', 'dish sponge detergent bleach cleaner cleaning tissue towel trash'),
)


def department(name):
    words = set(re.findall(r'[a-z]+', name.casefold()))
    def matches(terms):
        return any(word in words or word + 's' in words or word + 'es' in words for word in terms.split())
    # Frozen foods and cleaning products take precedence over their ingredients.
    for key in ('frozen', 'cleaning'):
        entry = next(d for d in DEPARTMENTS if d[0] == key)
        if matches(entry[3]):
            return key
    if 'oil' in words:
        return 'pantry'
    for key, _, _, terms in DEPARTMENTS:
        if matches(terms):
            return key
    return 'other'


def shopping_sections(items):
    groups = {key: dict(key=key, icon=icon, title=title, rows=[]) for key, icon, title, _ in DEPARTMENTS}
    groups['other'] = dict(key='other', icon='🛍️', title='Other / check in store', rows=[])
    cart = []
    for item in items:
        claims = list(item.claims.all())
        row = dict(item=item, total_units=item.quantity + sum(c.quantity for c in claims if c.kind == 'own'),
                   group_label=' + '.join(c.member.display_name for c in claims), list_title=item.list.title)
        if item.is_checked:
            cart.append(row)
        else:
            groups[department(item.name)]['rows'].append(row)
    return [g for g in groups.values() if g['rows']], cart
