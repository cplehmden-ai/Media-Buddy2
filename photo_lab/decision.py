from collections import Counter

def consensus(results, threshold):
    """Four clockwise input rotations; map predictions back to original input."""
    if len(results) != 4:
        raise ValueError('Vier Ergebnisse erforderlich')
    votes = Counter((r+k)%4 for r,(k,p,t) in enumerate(results))
    winner,count = votes.most_common(1)[0]
    scores = [float(p[k])*100 for r,(k,p,t) in enumerate(results) if (r+k)%4 == winner]
    mean = sum(scores)/len(scores)
    # Experimental: allow lower-scoring supporting votes, but require one
    # strong vote and a majority mean of at least 75% of the threshold.
    accepted = count >= 3 and max(scores) >= threshold and mean >= .75*threshold
    return winner,accepted,votes,mean
