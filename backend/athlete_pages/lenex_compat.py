"""Compatibility projection for LenexPy 3.0.2's ordered XML reader.

Only the XML envelope is adjusted. LenexPy remains responsible for decoding
all competition values. Unused contact/qualification metadata is not imported.
"""
import xml.etree.ElementTree as ET

from lenexpy.decoder.lef_decoder import decode_lef_bytes


# The supported child elements in LenexPy declaration order. Wrappers whose
# children are records (CLUBS, EVENTS, etc.) retain their source order.
_CHILDREN = {
    'LENEX': ('CONSTRUCTOR', 'MEETS'),
    'MEET': ('CLUBS', 'SESSIONS'),
    'CLUB': ('ATHLETES', 'RELAYS'),
    'SESSION': ('EVENTS',),
    'EVENT': ('AGEGROUPS', 'HEATS', 'SWIMSTYLE'),
    'AGEGROUP': ('RANKINGS',),
    'ATHLETE': ('ENTRIES', 'RESULTS'),
    'RELAY': ('ENTRIES', 'RESULTS'),
    'ENTRY': ('RELAYPOSITIONS',),
    'RESULT': ('RELAYPOSITIONS',),
}


def decode_competition(xml):
    tree = ET.fromstring(xml)
    if len(tree.findall('./MEETS/MEET')) != 1:
        raise ValueError('Ожидается одно соревнование в файле LENEX.')
    missing_clubs = set()
    missing_birthdates = set()
    missing_names = {}
    entry_statuses = {}
    for node in tree.iter():
        order = _CHILDREN.get(node.tag)
        if order is not None:
            children = list(node)
            node[:] = [child for tag in order for child in children if child.tag == tag]
        # Splash exports UNATTACHED clubs without a name. Empty means missing,
        # not a guessed team name.
        if node.tag == 'CLUB' and not node.get('name'):
            missing_clubs.add(node)
            node.set('name', '__SWIMTAB_MISSING__')
        # LenexPy requires a birthdate even for exports that intentionally
        # omit it. The placeholder exists only during decoding.
        if node.tag == 'ATHLETE' and not node.get('birthdate'):
            missing_birthdates.add(node)
            node.set('birthdate', '0001-01-01')
        # Splash may export incomplete names (e.g. lastname only).
        # LenexPy requires both attributes; preserve the actual absence.
        if node.tag == 'ATHLETE':
            for field in ('firstname', 'lastname'):
                if not node.get(field):
                    missing_names.setdefault(node, []).append(field)
                    node.set(field, '__SWIMTAB_MISSING__')
        if node.tag == 'ENTRY' and node.get('status') not in (None, 'EXH', 'RJC', 'SICK', 'WDR'):
            entry_statuses[node] = node.attrib.pop('status')
    data = decode_lef_bytes(ET.tostring(tree, encoding='utf-8'))
    # Fail closed if the library silently skipped any relevant record.
    meet = data.meet
    if meet is not None:
        events = [event for session in meet.sessions for event in session.events]
        athletes = [athlete for club in meet.clubs for athlete in club.athletes]
        relays = [relay for club in meet.clubs for relay in club.relays]
        checks = (
            ('./MEETS/MEET/SESSIONS/SESSION', len(meet.sessions)),
            ('.//SESSIONS/SESSION/EVENTS/EVENT', len(events)),
            ('.//EVENT/HEATS/HEAT', sum(len(event.heats) for event in events)),
            ('.//EVENT/AGEGROUPS/AGEGROUP/RANKINGS/RANKING',
             sum(len(group.rankings) for event in events for group in event.agegroups)),
            ('.//CLUBS/CLUB', len(meet.clubs)),
            ('.//CLUB/ATHLETES/ATHLETE', len(athletes)),
            ('.//CLUB/RELAYS/RELAY', len(relays)),
            ('.//ENTRIES/ENTRY', sum(len(person.entries) for person in athletes + relays)),
            ('.//RESULTS/RESULT', sum(len(person.results) for person in athletes + relays)),
            ('.//RELAYPOSITIONS/RELAYPOSITION',
             sum(len(record.relay_positions) for person in athletes + relays
                 for record in person.entries + person.results)),
        )
        for path, count in checks:
            if len(tree.findall(path)) != count:
                raise ValueError(f'LenexPy did not decode all records: {path}')
        # Restore source absence and extended entry status after decoding.
        # These transient objects are converted to our own domain model next.
        for club_xml, club in zip(tree.findall('.//CLUBS/CLUB'), meet.clubs):
            if club_xml in missing_clubs:
                club.name = ''
            for person_xml, person in zip(club_xml.findall('./ATHLETES/ATHLETE'), club.athletes):
                if person_xml in missing_birthdates:
                    person.birthdate = None
                for field in missing_names.get(person_xml, ()):
                    setattr(person, field, '')
                for entry_xml, entry in zip(person_xml.findall('./ENTRIES/ENTRY'), person.entries):
                    if entry_xml in entry_statuses:
                        entry.status = entry_statuses[entry_xml]
            for relay_xml, relay in zip(club_xml.findall('./RELAYS/RELAY'), club.relays):
                for entry_xml, entry in zip(relay_xml.findall('./ENTRIES/ENTRY'), relay.entries):
                    if entry_xml in entry_statuses:
                        entry.status = entry_statuses[entry_xml]
    return data
