import { test, expect } from '@playwright/test'
import {
  chooseWindow,
  fmtRate,
  fteFor,
  isListCode,
  joinAnd,
  latestFte,
  latestWindowKey,
  levelPct,
  offenseCount,
  oneSidedChance,
  ordinal,
  rateCodeLabel,
  rateCodePhrase,
  rateCodes,
  ratioPercent,
  windowKey,
  windowKeys,
  windowLabel,
  windowYears,
} from '../src/lib/rates'
import type { RateRules } from '../src/lib/types'

const SAMPLE_RULES = {
  minFte: 1000,
  ciLevel: 0.95,
  windows: [
    [2015, 2017],
    [2017, 2019],
    [2022, 2024],
  ],
  codes: {
    burglary: ['burglary'],
    violent: ['murder', 'rape', 'robbery', 'aggravated_assault'],
    rape: ['rape'],
  },
  lists: {
    codes: ['violent', 'criminal_xmvt', 'burglary'],
  },
} as unknown as RateRules

test.describe('frontend/src/lib/rates.ts unit tests', () => {
  test('fteFor and latestFte handle valid, zero, missing, and null inputs', () => {
    expect(fteFor(null, 2024)).toBeNull()
    expect(fteFor({ fteByYear: { '2023': 0, '2024': 12345 } }, 2023)).toBeNull()
    expect(fteFor({ fteByYear: { '2023': 0, '2024': 12345 } }, 2024)).toBe(12345)
    expect(latestFte({ fteByYear: { '2022': 1000, '2024': 2500, '2023': 2000 } })).toEqual({
      year: 2024,
      fte: 2500,
    })
    expect(latestFte({ fteByYear: {} })).toBeNull()
  })

  test('number and wording formatters', () => {
    expect(fmtRate(31.01)).toBe('31.01')
    expect(fmtRate(1204.5)).toBe('1,204.50')
    expect(ordinal(1)).toBe('1st')
    expect(ordinal(2)).toBe('2nd')
    expect(ordinal(3)).toBe('3rd')
    expect(ordinal(11)).toBe('11th')
    expect(ordinal(12)).toBe('12th')
    expect(ordinal(13)).toBe('13th')
    expect(ordinal(21)).toBe('21st')
    expect(ordinal(111)).toBe('111th')
    expect(joinAnd([])).toBe('')
    expect(joinAnd(['A'])).toBe('A')
    expect(joinAnd(['A', 'B'])).toBe('A and B')
    expect(joinAnd(['A', 'B', 'C'])).toBe('A, B and C')
    expect(offenseCount(1, 'rape')).toBe('1 rape')
    expect(offenseCount(3, 'rape')).toBe('3 rapes')
    expect(ratioPercent([1, 4])).toBe('25%')
    expect(ratioPercent([5, 4], true)).toBe('25%')
    expect(levelPct(SAMPLE_RULES)).toBe(95)
    expect(oneSidedChance(SAMPLE_RULES)).toBe('1 in 40')
  })

  test('window helpers and selection', () => {
    expect(windowKey([2022, 2024])).toBe('2022-2024')
    expect(windowKeys(SAMPLE_RULES)).toEqual(['2015-2017', '2017-2019', '2022-2024'])
    expect(latestWindowKey(SAMPLE_RULES)).toBe('2022-2024')
    expect(windowYears('2022-2024')).toEqual([2022, 2024])
    expect(windowLabel('2022-2024')).toBe('2022–2024')
    expect(chooseWindow(SAMPLE_RULES, '2017-2019', 2024)).toBe('2017-2019')
    expect(chooseWindow(SAMPLE_RULES, 'invalid', 2019)).toBe('2017-2019')
    expect(chooseWindow(SAMPLE_RULES, null, null)).toBe('2022-2024')
  })

  test('rate code ordering and labels', () => {
    expect(rateCodes(SAMPLE_RULES)).toEqual(['violent', 'burglary', 'rape'])
    expect(isListCode('violent', SAMPLE_RULES)).toBe(true)
    expect(isListCode('rape', SAMPLE_RULES)).toBe(false)
    expect(rateCodeLabel('violent')).toBeTruthy()
    expect(rateCodePhrase('violent')).toBeTruthy()
  })
})
