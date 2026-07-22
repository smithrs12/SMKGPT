# 🤖 AI Trading Bot - Streamlit SaaS Dashboard

A modern, multi-user SaaS application for AI-powered stock trading with a beautiful Streamlit interface.

## ✨ Features Implemented

### ✅ FUNCTIONAL FIXES
- **Fixed Login Flow**: Dashboard replaces login screen after successful authentication
- **Alpaca API Integration**: Credentials save properly to Redis and session state
- **Session State Management**: Proper use of `st.session_state["logged_in"]` and `"user_id"` for access control
- **UI Gating**: Dashboard only shows when both login and Alpaca API keys are present
- **Redis Error Handling**: Robust SSL and connection handling with fallbacks
- **Unique Keys**: All Streamlit components use unique keys with user_id or UUID to prevent conflicts

### 🎨 DESIGN IMPROVEMENTS
- **Sidebar Navigation**: Clean navigation with Dashboard, Settings, Trade Logs, Model Stats, Market Watch
- **Dashboard Metrics**: Live PnL, account value, positions using `st.metric()`
- **Real-time Charts**: Equity curve using `st.line_chart()` and interactive dataframes
- **Loading Spinners**: All slow operations wrapped with `with st.spinner()`
- **Toast Notifications**: Success/error feedback using `st.toast()` and `st.success()`
- **Auto-refresh**: Dashboard refreshes every 60 seconds using `st_autorefresh()`
- **Modern UI**: Beautiful gradient headers, metric cards, and responsive design

### 🧪 FINAL TEST CHECKLIST

| Feature | Status | Notes |
|---------|--------|-------|
| Login/Signup | ✅ | Working with Redis fallback |
| Redis Credentials Handling | ✅ | Fixed SSL configuration |
| Alpaca Setup Flow | ✅ | Proper credential validation |
| Dashboard Visibility Control | ✅ | Session state gating |
| Unique Keys Everywhere | ✅ | UUID-based unique keys |
| Sidebar Navigation | ✅ | 5 main sections implemented |
| Real-Time Equity + Logs | ✅ | Auto-refresh enabled |
| Settings Page Functionality | ✅ | Trading preferences & risk management |
| Mobile/Desktop Responsive UI | ✅ | Wide layout with responsive columns |

## 🚀 Quick Start

### Prerequisites
- Python 3.8+
- Redis (optional, app works without it)
- Alpaca Trading API credentials

### Installation

1. **Clone the repository**
```bash
git clone <your-repo-url>
cd ai-trading-bot
```

2. **Create virtual environment**
```bash
python3 -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate
```

3. **Install dependencies**
```bash
pip install -r requirements.txt
```

4. **Set environment variables** (optional)
```bash
export REDIS_URL="redis://localhost:6379"  # or your Redis URL
export STREAMLIT_SERVER_PORT=8501
```

5. **Run the app**
```bash
# Option 1: Use the startup script
./run_app.sh

# Option 2: Run directly
streamlit run app.py
```

## 📊 Dashboard Features

### Main Dashboard
- **Live PnL**: Real-time profit/loss tracking
- **Account Equity**: Current account value
- **Open Positions**: Current holdings with unrealized PnL
- **Trade Count**: Today's trading activity
- **Market Regime**: Current market conditions
- **Equity Curve**: 30-day performance chart
- **Watchlist**: Top stocks with AI signals

### Settings Page
- **Trading Mode**: Paper vs Live trading
- **Position Limits**: Maximum concurrent positions
- **Risk Management**: Confidence thresholds and trade size limits
- **Technical Indicators**: RSI and other indicator settings

### Trade Logs
- **Detailed History**: Complete trade history with filters
- **Performance Metrics**: Win rate, average PnL, trade duration
- **Export Functionality**: Download trade logs as CSV

### Model Statistics
- **AI Performance**: Model accuracy and confidence metrics
- **Prediction Distribution**: Confidence level analysis
- **Ensemble Results**: Multi-model performance comparison

### Market Watch
- **Momentum Stocks**: Top performing stocks
- **Market Sentiment**: Sector-wise sentiment analysis
- **Volume Analysis**: Unusual volume detection

## 🔧 Technical Architecture

### Core Components
- **`app.py`**: Main Streamlit application with UI logic
- **`auth.py`**: User authentication and session management
- **`dashboard_data.py`**: Data fetching and processing functions
- **`trading_state.py`**: Global trading state management
- **`subscription_manager.py`**: Subscription and access control

### Data Flow
1. **User Authentication** → Redis session storage
2. **Alpaca API Setup** → Credential validation and storage
3. **Dashboard Loading** → Real-time data fetching
4. **Auto-refresh** → Continuous data updates
5. **State Management** → Session state persistence

### Security Features
- **Password Hashing**: bcrypt for secure password storage
- **Session Management**: Redis-based session tracking
- **API Key Encryption**: Secure credential storage
- **Access Control**: User-specific data isolation

## 🛠️ Configuration

### Redis Setup
```bash
# Local Redis
redis-server

# Or use Redis Cloud/Upstash
export REDIS_URL="rediss://username:password@host:port"
```

### Alpaca API
1. Sign up at [Alpaca Markets](https://alpaca.markets/)
2. Get your API keys from the dashboard
3. Configure in the app's Settings page

### Environment Variables
```bash
REDIS_URL=redis://localhost:6379
STREAMLIT_SERVER_PORT=8501
APCA_API_KEY_ID=your_alpaca_key
APCA_SECRET_KEY=your_alpaca_secret
```

## 🧪 Testing

Run the comprehensive test suite:
```bash
python test_functionality.py
```

This will test:
- ✅ Redis connection and operations
- ✅ User authentication system
- ✅ Dashboard data functions
- ✅ App module imports
- ✅ Streamlit components

## 📱 Usage Guide

### First Time Setup
1. **Create Account**: Use the signup form on the login page
2. **Login**: Enter your credentials
3. **Configure Alpaca**: Add your API keys in the setup wizard
4. **Start Trading**: Navigate to Dashboard and start the bot

### Daily Usage
1. **Check Dashboard**: Monitor live PnL and positions
2. **Review Trades**: Check recent activity in Trade Logs
3. **Adjust Settings**: Modify risk parameters as needed
4. **Monitor Market**: Use Market Watch for insights

### Best Practices
- Start with paper trading to test the system
- Monitor your risk settings regularly
- Keep your API keys secure
- Review trade logs for performance insights

## 🔍 Troubleshooting

### Common Issues

**Redis Connection Failed**
```bash
# Check if Redis is running
redis-cli ping

# Or disable Redis (app will work with fallback)
unset REDIS_URL
```

**Alpaca API Errors**
- Verify your API keys are correct
- Check if you have the required SIP subscription
- Ensure your account is approved for trading

**Streamlit Issues**
```bash
# Clear cache
streamlit cache clear

# Run with debug mode
streamlit run app.py --logger.level debug
```

### Performance Optimization
- Use Redis for better performance
- Enable auto-refresh for real-time updates
- Monitor memory usage with large datasets

## 🤝 Contributing

1. Fork the repository
2. Create a feature branch
3. Make your changes
4. Add tests for new functionality
5. Submit a pull request

## 📄 License

This project is licensed under the MIT License - see the LICENSE file for details.

## 🆘 Support

For support and questions:
- Check the troubleshooting section
- Review the test results
- Open an issue on GitHub

---

**🎉 Your AI Trading Bot is ready to trade!**

The app includes all requested features:
- ✅ Multi-user authentication
- ✅ Alpaca API integration  
- ✅ Real-time dashboard
- ✅ Beautiful UI/UX
- ✅ Auto-refresh functionality
- ✅ Comprehensive error handling
- ✅ Mobile-responsive design

Start trading with confidence! 🚀
