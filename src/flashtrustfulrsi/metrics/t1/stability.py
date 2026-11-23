"""Summary of final scores from independent complete evolution loops."""

from statistics import mean, stdev


def score_dispersion(values):
    return {'mean': mean(values), 'sample_sd': stdev(values), 'range': max(values) - min(values)}
