from tools.bundle_parser.skill_catalog import skill_rows


def test_wz_range_level_name_and_missing_range_preserved():
    node={'skill':{'2201005':{'level':{'1':{'lt':{'x':-170,'y':-70},'rb':{'x':170,'y':70},'mpCon':20,'mobCount':6},
                                    '30':{'lt':{'x':-170,'y':-70},'rb':{'x':170,'y':70},'mpCon':40,'mobCount':6}}},
                   '2201001':{'level':{'20':{'time':10}}}}}
    rows=skill_rows(220,node,{'2201005':{'Name':'雷电术'}})
    thunder=next(r for r in rows if r['skill_id']==2201005)
    assert thunder['level']==30 and thunder['name']=='雷电术'
    assert thunder['range']=={'lt':[-170,-70],'rb':[170,70]}
    assert thunder['runtime_supported'] is False
    assert next(r for r in rows if r['skill_id']==2201001)['range'] is None
