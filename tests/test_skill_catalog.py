from tools.bundle_parser.skill_catalog import skill_rows


def test_wz_range_level_name_and_missing_range_preserved():
    node={'skill':{'2201005':{'level':{'1':{'lt':{'x':-170,'y':-70},'rb':{'x':170,'y':70},'mpCon':20,'mobCount':6},
                                    '30':{'lt':{'x':-170,'y':-70},'rb':{'x':170,'y':70},'mpCon':40,'mobCount':6}}},
                   '2201001':{'level':{'20':{'time':10}}}}}
    rows=skill_rows(220,node,{'2201005':{'Name':'雷电术'}})
    thunder=next(r for r in rows if r['skill_id']==2201005)
    assert thunder['level']==30 and thunder['name']=='雷电术'
    assert thunder['range']=={'lt':[-170,-70],'rb':[170,70]}
    assert thunder['runtime_supported'] is True
    assert next(r for r in rows if r['skill_id']==2201001)['range'] is None


def test_cooltime_and_effect_duration_get_ten_percent_margin():
    node = {'skill': {
        '22131001': {'level': {'1': {'cooltime': 60}, '20': {'cooltime': 40, 'time': 20}}},
        '2201005': {'level': {'30': {'time': 10}},
                    'effect': {'0': {'delay': 75}, '1': {'delay': 75}}},
    }}
    rows = {r['skill_id']: r for r in skill_rows(221, node, {})}
    assert rows[22131001]['cooldown_ms'] == 40000
    assert rows[22131001]['cast_interval_ms'] == 44000
    assert rows[22131001]['cooldown_source'] == 'Skill/221/skill/22131001/level/20/cooltime'
    assert rows[2201005]['cooldown_ms'] is None
    assert rows[2201005]['effect_duration_ms'] == 150
    assert rows[2201005]['cast_interval_ms'] == 165


def test_thunderbolt_seven_effect_frames_give_578ms():
    skill = {'level': {'30': {}}, 'effect': {str(i): {'delay': 75} for i in range(7)}}
    row = skill_rows(220, {'skill': {'2201005': skill}}, {})[0]
    assert row['effect_duration_ms'] == 525
    assert row['cast_interval_ms'] == 578
    assert row['cast_interval_source'] == 'wz_effect_1.1'


def test_linked_effect_frames_count_each_display_and_cooltime_does_not_shorten_effect():
    skill = {'level': {'1': {'cooltime': .1}}, 'effect': {
        '0': {'delay': 75}, '1': {'$type': 'uol', 'value': '0'},
        '2': {'$type': 'uol', 'value': '1'}}}
    row = skill_rows(220, {'skill': {'2201005': skill}}, {})[0]
    assert row['effect_duration_ms'] == 225
    assert row['cast_interval_ms'] == 248


def test_incomplete_or_nested_effect_is_unknown_instead_of_partial_sum():
    for effect in ({'0': {'delay': 75}, '1': {}},
                   {'0': {'$type': 'uol', 'value': '0'}},
                   {'0': {'0': {'delay': 75}}}):
        row = skill_rows(220, {'skill': {'2201005': {'level': {'1': {}}, 'effect': effect}}}, {})[0]
        assert row['effect_duration_ms'] is None
        assert row['cast_interval_ms'] is None
