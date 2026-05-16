import math


def norm_cdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def norm_pdf(x):
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def black76_price(F, K, T, r, sigma, option_type='call'):
    """
    Black-76 futures option pricing
    F: futures price
    K: strike
    T: time to expiry in years
    r: risk-free rate
    sigma: implied volatility
    option_type: 'call' or 'put'
    """
    if T <= 0:
        if option_type == 'call':
            return math.exp(-r * T) * max(F - K, 0.0)
        else:
            return math.exp(-r * T) * max(K - F, 0.0)

    if sigma <= 0:
        if option_type == 'call':
            return math.exp(-r * T) * max(F - K, 0.0)
        else:
            return math.exp(-r * T) * max(K - F, 0.0)

    sqrtT = math.sqrt(T)
    d1 = (math.log(F / K) + 0.5 * sigma * sigma * T) / (sigma * sqrtT)
    d2 = d1 - sigma * sqrtT
    disc = math.exp(-r * T)

    if option_type.lower() == 'call':
        return disc * (F * norm_cdf(d1) - K * norm_cdf(d2))
    else:
        return disc * (K * norm_cdf(-d2) - F * norm_cdf(-d1))


def black76_greeks(F, K, T, r, sigma, option_type='call'):
    """
    Returns Black-76 greeks for futures options:
    delta, gamma, vega, theta
    Notes:
    - delta is with respect to futures price F
    - vega is per 1.00 vol change, not per 1%
    - theta is per year
    """
    if T <= 0 or sigma <= 0:
        return {
            'delta': None,
            'gamma': None,
            'vega': None,
            'theta': None
        }

    sqrtT = math.sqrt(T)
    d1 = (math.log(F / K) + 0.5 * sigma * sigma * T) / (sigma * sqrtT)
    d2 = d1 - sigma * sqrtT
    disc = math.exp(-r * T)
    pdf_d1 = norm_pdf(d1)

    if option_type.lower() == 'call':
        delta = disc * norm_cdf(d1)
        theta = (
            -disc * F * pdf_d1 * sigma / (2.0 * sqrtT)
            + r * disc * (F * norm_cdf(d1) - K * norm_cdf(d2))
        )
    else:
        delta = -disc * norm_cdf(-d1)
        theta = (
            -disc * F * pdf_d1 * sigma / (2.0 * sqrtT)
            + r * disc * (K * norm_cdf(-d2) - F * norm_cdf(-d1))
        )

    gamma = disc * pdf_d1 / (F * sigma * sqrtT)
    vega = disc * F * pdf_d1 * sqrtT

    return {
        'delta': delta,
        'gamma': gamma,
        'vega': vega,
        'theta': theta
    }


def implied_vol_black76(mid_price, F, K, T, r, option_type='call',
                        tol=1e-8, max_iter=200):
    """
    Solve implied vol from option mid price using bisection.
    Robust and stable for most practical use cases.
    """
    if mid_price <= 0:
        return None

    # Arbitrage lower bound (discounted intrinsic)
    intrinsic = math.exp(-r * T) * max(F - K, 0.0) if option_type.lower() == 'call' \
        else math.exp(-r * T) * max(K - F, 0.0)

    if mid_price < intrinsic - 1e-10:
        return None

    low = 1e-8
    high = 5.0  # 500% vol upper bound

    price_low = black76_price(F, K, T, r, low, option_type)
    price_high = black76_price(F, K, T, r, high, option_type)

    if mid_price < price_low - 1e-10 or mid_price > price_high + 1e-10:
        return None

    for _ in range(max_iter):
        mid_vol = 0.5 * (low + high)
        price = black76_price(F, K, T, r, mid_vol, option_type)

        if abs(price - mid_price) < tol:
            return mid_vol

        if price < mid_price:
            low = mid_vol
        else:
            high = mid_vol

    return 0.5 * (low + high)


def calc_iv_and_greeks_from_mid(F, K, T, r, mid_price, option_type='call'):
    iv = implied_vol_black76(
        mid_price=mid_price,
        F=F,
        K=K,
        T=T,
        r=r,
        option_type=option_type
    )

    if iv is None:
        return {
            'iv': None,
            'delta': None,
            'gamma': None,
            'vega': None,
            'theta': None
        }

    greeks = black76_greeks(F, K, T, r, iv, option_type)

    return {
        'iv': iv,
        'delta': greeks['delta'],
        'gamma': greeks['gamma'],
        'vega': greeks['vega']/100,
        'theta': greeks['theta']/365
    }


if __name__ == '__main__':
    # Example
    F = 4869.6          # futures price
    K = 5050.0          # strike
    T = 30 / 365        # 30 days to expiry
    r = 0.04            # 4% risk-free rate
    mid_price = 85.0    # option mid price
    option_type = 'call'

    result = calc_iv_and_greeks_from_mid(F, K, T, r, mid_price, option_type)

    print("Implied Volatility:", result['iv'])
    print("Delta:", result['delta'])
    print("Gamma:", result['gamma'])
    print("Vega (per 1% vol):", result['vega'])
    print("Theta (per year):", result['theta'])
    print("Theta (per day):", result['theta'] / 365 if result['theta'] is not None else None)
    print("Vega per 1% vol:", result['vega'] / 100 if result['vega'] is not None else None)