"""Bounded Soul and Sword progression verified against the original x86 fixtures."""
import bisect
import json
from pathlib import Path

DATA=json.loads((Path(__file__).resolve().parent/'data/knowledge-evidence.json').read_text(encoding='utf-8'))
EXPERIENCE=tuple(row['values'][0] for row in DATA['experience_table'])
POINTS=tuple(row['values'][1] for row in DATA['experience_table'])
assert len(EXPERIENCE)==len(POINTS)==201 and EXPERIENCE[50]==63118 and EXPERIENCE[100]==1022268
SOUL_ID=14
CAT_ABILITY=1270
SOUL_COEFFICIENTS=(1,0,4,5)
SWORD_ID=18
SWORD_COEFFICIENTS=(6,0,0,4)


def level_for_experience(value,cap=100):
    return max(0,min(cap,bisect.bisect_right(EXPERIENCE[:cap+1],value)-1))


def level_for_points(value):
    return max(0,min(100,bisect.bisect_right(POINTS[:101],value)-1))


def initial_points(appearance):
    levels=list(appearance[:4])
    if len(levels)!=4 or any(type(level) is not int or not 1<=level<=99 for level in levels):
        raise ValueError('invalid initial base stats')
    points=[POINTS[level] for level in levels]
    while sum(levels)>350:
        index=max(range(4),key=lambda i:(levels[i],-i))
        levels[index]-=1
        points[index]=POINTS[levels[index]]
    return tuple(points)


def stat_levels(points):
    if len(points)!=4 or any(type(point) is not int or not 0<=point<=1200 for point in points):
        raise ValueError('invalid base progress')
    return tuple(level_for_points(point) for point in points)


def maximum_mp(points,race):
    intelligence=stat_levels(points)[2]
    if race==10: return 5
    multiplier={4:4,5:5,8:1,9:1}.get(race,3)
    return intelligence*multiplier


def soul_cap(race):
    if type(race) is not int or not 0<=race<=10:
        raise ValueError('undefined race cannot cast Soul')
    return 100 if race==6 else 50


def grow_soul_once(original):
    return _grow_once(original,SOUL_COEFFICIENTS,3)


def sword_cap(race):
    if type(race) is not int or not 0<=race<=10:
        raise ValueError('undefined race cannot use Sword')
    return 100 if race==3 else 50


def advance_sword(experience,race):
    """Local +10 saturation, preserving an existing native-valid cap50 plateau."""
    cap=sword_cap(race)
    upper=EXPERIENCE[51]-1 if cap==50 else EXPERIENCE[100]
    if type(experience) is not int or not 0<=experience<=upper:
        raise ValueError('unsupported saved Sword experience')
    return (experience if experience>=EXPERIENCE[cap] else
            min(EXPERIENCE[cap],experience+10))


def grow_sword_once(original):
    return _grow_once(original,SWORD_COEFFICIENTS,0)


def _grow_once(original,coefficients,dominant):
    """One native level-increasing event, regardless of the XP jump size."""
    points=list(original)
    levels=list(stat_levels(points))
    changes=(dominant,) if sum(levels)>=350 else range(4)
    for index in changes:
        points[index]=min(POINTS[100],points[index]+coefficients[index])
        levels[index]=max(5,min(100,level_for_points(points[index])))
        if points[index]<POINTS[5]: points[index]=POINTS[5]
        reduced=set()
        while sum(levels)>350:
            other=max((i for i in range(4) if i!=index),key=lambda i:(levels[i],-i))
            levels[other]=max(0,levels[other]-1)
            reduced.add(other)
        for other in reduced:
            points[other]=POINTS[levels[other]]
    return tuple(points)
